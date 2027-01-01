import io
import logging
import os
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request
from urllib.request import urlopen

import numpy

from .countryFlagChoices import (
    COUNTRY_FLAG_DEFAULT_POSITION, COUNTRY_FLAG_POSITIONS,
    COUNTRY_FLAG_STAR_COUNT_RESERVED_POSITION,
)
from PIL import Image
from PIL import ImageOps


logger = logging.getLogger('indi_allsky')


class IndiAllskyCountryFlagOverlay(object):
    """Cache and composite an optional country flag.

    Both explicit coordinates take precedence over the selected corner. If either
    coordinate is missing, the configured corner remains the fallback placement.
    """

    FLAG_HEIGHT = 112
    STAR_COUNT_RESERVED_HEIGHT = 120
    FLAG_MARGIN = 12
    DOWNLOAD_TIMEOUT = 5
    CACHE_RELOAD_INTERVAL = 5.0
    MAX_DOWNLOAD_BYTES = 256 * 1024
    MAX_FLAG_DIMENSION = 4096
    MAX_FLAG_PIXELS = 16 * 1024 * 1024
    FLAG_SOURCE_WIDTH = 320
    FLAG_URL = 'https://flagcdn.com/w{0:d}/{1:s}.png'

    def __init__(self, config):
        self.config = config
        varlib_folder = Path(self.config.get('VARLIB_FOLDER', '/var/lib/indi-allsky'))
        self.cache_folder = varlib_folder / 'country_flags'
        self._country = None
        self._image = None
        self._next_load_attempt = 0.0
        self.last_bounds = None

    @classmethod
    def _validate_dimensions(cls, flag):
        """Reject unreasonable dimensions before decoding image pixels."""
        if (
                flag.width < 1
                or flag.height < 1
                or flag.width > cls.MAX_FLAG_DIMENSION
                or flag.height > cls.MAX_FLAG_DIMENSION
                or flag.width * flag.height > cls.MAX_FLAG_PIXELS
        ):
            raise ValueError('Country flag image dimensions are too large')

    @classmethod
    def _validate_flag(cls, flag):
        """Validate a cached image without converting or resizing its pixels."""
        if flag.format != 'PNG':
            raise ValueError('Country flag cache must be a PNG image')

        cls._validate_dimensions(flag)

        # Replace flags cached at a lower resolution, which would be enlarged and
        # look blurred. They are still rendered until the download succeeds.
        if flag.width < cls.FLAG_SOURCE_WIDTH:
            raise ValueError('Country flag cache resolution is too low')

        flag.verify()

    @classmethod
    def _prepare_flag(cls, flag):
        # Check dimensions before decoding/resizing so a small compressed file
        # cannot expand into an unexpectedly large image in memory.
        cls._validate_dimensions(flag)

        flag = flag.convert('RGBA')
        width = max(1, int(round(flag.width * cls.FLAG_HEIGHT / flag.height)))
        flag = flag.resize((width, cls.FLAG_HEIGHT), Image.Resampling.LANCZOS)
        return numpy.asarray(flag)

    def cache_is_valid(self, country):
        """Check the local cache so Config saves do not spawn redundant workers."""
        country = str(country or '').strip().lower()
        if len(country) != 2 or not country.isalpha() or not country.isascii():
            return False

        cache_path = self.cache_folder / '{0:s}.png'.format(country)
        if not cache_path.is_file():
            return False

        try:
            with Image.open(cache_path) as flag:
                self._validate_flag(flag)
            return True
        except (OSError, ValueError):
            logger.warning('Cached country flag is invalid: %s', cache_path)
            return False

    def prepare_cache(self, country):
        """Download and validate a flag outside the image-capture pipeline."""
        country = str(country or '').strip().lower()
        if not country:
            return False

        if len(country) != 2 or not country.isalpha() or not country.isascii():
            logger.error('Invalid country flag code: %s', country)
            return False

        cache_path = self.cache_folder / '{0:s}.png'.format(country)
        if self.cache_is_valid(country):
            return True

        request = Request(
            self.FLAG_URL.format(self.FLAG_SOURCE_WIDTH, country),
            headers={'User-Agent': 'indi-allsky country flag overlay'},
        )

        try:
            with urlopen(request, timeout=self.DOWNLOAD_TIMEOUT) as response:
                content = response.read(self.MAX_DOWNLOAD_BYTES + 1)
            if not content or len(content) > self.MAX_DOWNLOAD_BYTES:
                raise ValueError('Country flag response is empty or too large')

            with Image.open(io.BytesIO(content)) as flag:
                self._prepare_flag(flag)

            self.cache_folder.mkdir(parents=True, exist_ok=True)
            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                        mode='wb',
                        dir=self.cache_folder,
                        prefix='{0:s}.'.format(country),
                        suffix='.tmp',
                        delete=False,
                ) as temp_file:
                    temp_path = Path(temp_file.name)
                    temp_file.write(content)

                # Same-directory replacement is atomic and each download has
                # its own temporary file, even when requests overlap.
                os.replace(temp_path, cache_path)
                temp_path = None
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)

            return True
        except (OSError, URLError, TimeoutError, ValueError) as e:
            logger.warning('Unable to download country flag %s: %s', country.upper(), e)
            return False

    def _load_flag(self, country):
        """Load only from the local cache; never perform network I/O here."""
        cache_path = self.cache_folder / '{0:s}.png'.format(country)
        if not cache_path.is_file():
            return None

        try:
            with Image.open(cache_path) as flag:
                return self._prepare_flag(flag)
        except (OSError, ValueError) as e:
            logger.warning('Cached country flag is invalid: %s (%s)', cache_path, e)
            return None

    def apply(self, image_data, bit_depth=None):
        """Composite the cached flag in place and expose its rendered bounds.

        This method intentionally reads only the local cache. A processor that
        starts before cache preparation completes periodically retries local
        loading without blocking image capture on a network request.
        """
        self.last_bounds = None
        country = str(self.config.get('COUNTRY_FLAG', '') or '').strip().lower()
        if not country:
            self._country = None
            self._image = None
            self._next_load_attempt = 0.0
            return

        if country != self._country:
            self._country = country
            self._image = self._load_flag(country)
            self._next_load_attempt = (
                time.monotonic() + self.CACHE_RELOAD_INTERVAL
                if self._image is None else 0.0
            )
        elif self._image is None and time.monotonic() >= self._next_load_attempt:
            # The flag may have been downloaded after this processor first
            # checked the cache. Retry local loading periodically, never network.
            self._image = self._load_flag(country)
            self._next_load_attempt = (
                time.monotonic() + self.CACHE_RELOAD_INTERVAL
                if self._image is None else 0.0
            )

        if (
                self._image is None
                or image_data is None
                or image_data.ndim != 3
                or image_data.shape[2] != 3
        ):
            return

        if image_data.dtype not in (numpy.dtype(numpy.uint8), numpy.dtype(numpy.uint16)):
            logger.warning('Unsupported image dtype for country flag overlay: %s', image_data.dtype)
            return

        dtype_max = numpy.iinfo(image_data.dtype).max
        image_bit_depth = numpy.iinfo(image_data.dtype).bits
        effective_bit_depth = min(int(bit_depth or image_bit_depth), image_bit_depth)
        image_max = min((1 << effective_bit_depth) - 1, dtype_max)
        flag = self._image
        image_height, image_width = image_data.shape[:2]
        if image_width <= self.FLAG_MARGIN * 2 or image_height <= self.FLAG_MARGIN * 2:
            return

        # Fit within both image dimensions so short landscape/portrait
        # frames cannot produce negative placement coordinates or clipped slices.
        available_width = image_width - self.FLAG_MARGIN * 2
        available_height = image_height - self.FLAG_MARGIN * 2
        if flag.shape[1] > available_width or flag.shape[0] > available_height:
            flag = numpy.asarray(ImageOps.contain(
                Image.fromarray(flag),
                (available_width, available_height),
                method=Image.Resampling.LANCZOS,
            ))

        flag_height, flag_width = flag.shape[:2]
        # Explicit coordinates take precedence over the corner setting so users can
        # place the flag freely. Without both coordinates, retain corner defaults
        # for existing configurations and for newly selected corner positions.
        configured_x = self.config.get('COUNTRY_FLAG_X')
        configured_y = self.config.get('COUNTRY_FLAG_Y')
        if configured_x is not None and configured_y is not None:
            x = max(0, min(int(configured_x), image_width - flag_width))
            y = max(0, min(int(configured_y), image_height - flag_height))
        else:
            position = str(self.config.get('COUNTRY_FLAG_POSITION', COUNTRY_FLAG_DEFAULT_POSITION) or COUNTRY_FLAG_DEFAULT_POSITION).strip().lower()
            if position not in COUNTRY_FLAG_POSITIONS:
                position = COUNTRY_FLAG_DEFAULT_POSITION

            x = self.FLAG_MARGIN if position.endswith('left') else image_width - self.FLAG_MARGIN - flag_width
            if position == COUNTRY_FLAG_STAR_COUNT_RESERVED_POSITION:
                # Keep the flag above the default lower-left star-count label.
                y = max(self.FLAG_MARGIN, image_height - self.STAR_COUNT_RESERVED_HEIGHT - self.FLAG_MARGIN - flag_height)
            else:
                y = self.FLAG_MARGIN if position.startswith('top') else image_height - self.FLAG_MARGIN - flag_height
        if x + flag_width > image_width or y + flag_height > image_height:
            return

        image_crop = image_data[y:y + flag_height, x:x + flag_width]
        overlay_bgr = flag[:, :, :3][:, :, ::-1].astype(numpy.float32)
        overlay_bgr *= image_max / 255.0
        alpha = flag[:, :, 3:4].astype(numpy.float32) / 255.0
        composited = (
            image_crop.astype(numpy.float32) * (1.0 - alpha)
            + overlay_bgr * alpha
        )
        image_crop[:] = numpy.rint(composited).clip(0, image_max).astype(image_data.dtype)
        self.last_bounds = (int(x), int(y), int(flag_width), int(flag_height))
