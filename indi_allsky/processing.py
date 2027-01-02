import io
import re
from pathlib import Path
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import math
import random  # noqa: F401
import time
import signal
import numpy
import cv2
import psutil
from PIL import Image
from PIL import ImageFont
from PIL import ImageDraw
from fractions import Fraction
from pprint import pformat  # noqa: F401
import logging

import ephem
from sqlalchemy import func
from sqlalchemy import or_

from . import constants
from . import asi676mc

from . import stretch as stretch_classes
from .overlay.orb import IndiAllskyOrbGenerator
from .sqm import IndiAllskySqm
from .stars import IndiAllSkyStars
from .detectLines import IndiAllskyDetectLines
from .keogram import KeogramGenerator
from .draw import IndiAllSkyDraw
from .scnr import IndiAllskyScnr
from .denoise import IndiAllskyDenoise
from .stack import IndiAllskyStacker
from .overlay.cardinalDirsLabel import IndiAllskyCardinalDirsLabel
from .utils import IndiAllSkyDateCalcs
from .overlay.moonOverlay import IndiAllSkyMoonOverlay
from .overlay.imageLabelPositions import (
    IMAGE_LABEL_POSITION_PATTERN, IMAGE_LABEL_MIN_MARGIN_PX, IMAGE_LABEL_MARGIN_RATIO,
    IMAGE_LABEL_POSITION_DIRECTIVE, IMAGE_LABEL_LEGACY_DIRECTIVE_PATTERN,
)
from .overlay.lightgraphOverlay import IndiAllSkyLightgraphOverlay
from .overlay.imageOverlay import IndiAllSkyImageOverlay
from .overlay.overlay_constants import LOGO_OVERLAY_ASPECT_TOLERANCE
from .overlay.overlay_constants import LOGO_OVERLAY_MARGIN_RATIO
from .overlay.overlay_constants import LOGO_OVERLAY_MAX_HEIGHT_RATIO
from .overlay.overlay_constants import LOGO_OVERLAY_MAX_WIDTH_RATIO
from .install_location import get_install_location
from .overlay.countryFlagOverlay import IndiAllskyCountryFlagOverlay

from .capture_state import CameraCapabilities
from .dark_library import MAX_FRAME_CUT
from .dark_library import capability_origin
from .dark_library import frame_origin
from .dark_library import frame_size_fits
from .dark_library import origins_compatible

from .flask import db
from .flask.miscDb import miscDb
from .flask.models import IndiAllSkyDbBadPixelMapTable
from .flask.models import IndiAllSkyDbCameraTable
from .flask.models import IndiAllSkyDbDarkFrameTable
from .flask.models import IndiAllSkyDbTleDataTable
from .flask.models import NotificationCategory

from sqlalchemy.sql.expression import true as sa_true

from .exceptions import TimeOutException
from .exceptions import CalibrationNotFound
from .exceptions import BadImage
from .exceptions import KeogramMismatchException


logger = logging.getLogger('indi_allsky')


def _calibration_frame_order(model, current_temperature):
    return (
        model.gain.asc(),
        model.exposure.asc(),
        model.temp.is_(None).asc(),
        func.abs(model.temp - float(current_temperature)).asc(),
        model.createDate.desc(),
    )


def _usable_calibration_frame(query, model, shape, origin):
    """Return the first readable entry that fits the image size and position."""
    from astropy.io import fits

    height, width = shape[-2:]  # color images store their planes first
    query = query\
        .filter(or_(model.width.between(width, width + MAX_FRAME_CUT), model.width.is_(None), model.width == 0))\
        .filter(or_(model.height.between(height, height + MAX_FRAME_CUT), model.height.is_(None), model.height == 0))

    skipped = []
    result = None, None
    for entry in query:
        if not origins_compatible(origin, frame_origin(entry)):
            skipped.append('{0:s} (other sensor position)'.format(str(entry.filename)))
            continue

        path = Path(entry.getFilesystemPath())
        try:
            with fits.open(path, memmap=False) as hdulist:
                data = hdulist[0].data
        except (OSError, TypeError, ValueError) as e:
            skipped.append('{0:s} ({1:s})'.format(str(path), str(e)))
            continue

        if (
                data is None
                or data.shape[:-2] != shape[:-2]
                or not frame_size_fits(shape[-2:], origin, data.shape[-2:], frame_origin(entry))
        ):
            skipped.append('{0:s} (other image size)'.format(str(path)))
            continue

        result = path, data[..., :height, :width]
        break

    if skipped:
        logger.warning('Skipped %d unusable calibration files, first: %s', len(skipped), skipped[0])

    return result


class ImageProcessor(object):

    registration_exposure_thresh = 5.0

    __cfa_bgr_map = {
        'RGGB' : cv2.COLOR_BAYER_BG2BGR,
        'GRBG' : cv2.COLOR_BAYER_GB2BGR,
        'BGGR' : cv2.COLOR_BAYER_RG2BGR,
        'GBRG' : cv2.COLOR_BAYER_GR2BGR,  # untested
    }

    __cfa_gray_map = {
        'RGGB' : cv2.COLOR_BAYER_BG2GRAY,
        'GRBG' : cv2.COLOR_BAYER_GB2GRAY,
        'BGGR' : cv2.COLOR_BAYER_RG2GRAY,
        'GBRG' : cv2.COLOR_BAYER_GR2GRAY,
    }


    satellite_dict = {
        'iss' : {
            'title' : 'ISS (ZARYA)',
            'group' : constants.SATELLITE_VISUAL,
        },
        'hst' : {
            'title' : 'HST',
            'group' : constants.SATELLITE_VISUAL,
        },
        'tiangong' : {
            'title' : 'CSS (TIANHE)',
            'group' : constants.SATELLITE_VISUAL,
        },
    }


    cardinal_directions = ('N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW', 'N')


    def __init__(
        self,
        config,
        position_av,
        exposure_av,
        gain_av,
        binning_av,
        sensors_temp_av,
        sensors_user_av,
        night_av,
        astro_av,
    ):
        self.config = config

        self.position_av = position_av
        self.exposure_av = exposure_av
        self.gain_av = gain_av  # only use index 0 in this class
        self.binning_av = binning_av

        self.sensors_temp_av = sensors_temp_av  # 0 ccd_temp
        self.sensors_user_av = sensors_user_av  # 0 ccd_temp
        self.astro_av = astro_av
        self.night_av = night_av

        self.astro_darkness = None

        self._miscDb = miscDb(self.config)

        self._astrometric_data = dict()

        self._max_bit_depth = 8  # this will be scaled up (never down) as detected

        self._image_circle_alpha_mask_dict = dict()  # index for every bin mode

        self._overlay_dict = dict()  # cropped logo image, indexed by bin mode
        self._alpha_mask_dict = dict()  # cropped logo alpha, indexed by bin mode
        self._logo_overlay_origin_dict = dict()  # visible crop origin in the original logo canvas

        self._gamma_lut = None
        self._gamma_lut_gamma = None

        self.focus_mode = self.config.get('FOCUS_MODE', False)

        self.stack_method = self.config.get('IMAGE_STACK_METHOD', 'maximum')
        self.stack_count = self.config.get('IMAGE_STACK_COUNT', 1)

        self._text_color_rgb = [0, 0, 0]
        self._text_xy = [0, 0]
        self._text_anchor_pillow = 'la'
        self._text_size_pillow = 0
        self._text_font_height = 0
        self.chart_label_bounds = []
        self.label_position_dimensions = None
        self.label_position_image_dimensions = None
        self.label_position_bounds = None
        self.label_group_bounds = {}
        self._active_label_group_bounds = None
        self.chart_bounds = None
        self.logo_overlay_bounds = None

        self._libcamera_raw = False

        # contains the current stacked image
        self._image = None

        # contains the raw image data, data will be newest to oldest
        self.image_list = [None]  # element will be removed on first image

        self._dateCalcs = IndiAllSkyDateCalcs(self.config, self.position_av)


        # These are setup in add() after binning_av is populated
        self._detection_mask_dict = None
        self._adu_mask_dict = None
        self._sqm = None
        self._stars_detect = None
        self._lineDetect = None
        self._draw = None
        self._stacker = None
        self._stretch_o = None
        self._image_overlay_o = IndiAllSkyImageOverlay(self.config)
        self._country_flag_overlay = IndiAllskyCountryFlagOverlay(self.config)


        self._ia_scnr = IndiAllskyScnr(self.config, self.night_av)
        self._ia_denoise = IndiAllskyDenoise(self.config, self.night_av)
        self._cardinal_dirs_label = IndiAllskyCardinalDirsLabel(self.config)
        self._moon_overlay = IndiAllSkyMoonOverlay(self.config)
        self._lightgraph_overlay = IndiAllSkyLightgraphOverlay(self.config, self.position_av)

        self._camera_sqm_raw_mag = 0.0

        self._wb_mtf_night = 1
        self._wbb_mtf_lut = None
        self._wbg_mtf_lut = None
        self._wbr_mtf_lut = None

        self._orb = IndiAllskyOrbGenerator(self.config)
        self._orb.sun_alt_deg = self.config['NIGHT_SUN_ALT_DEG']
        self._orb.azimuth_offset = self.config['ORB_PROPERTIES'].get('AZ_OFFSET', 0.0)
        self._orb.retrograde = self.config['ORB_PROPERTIES'].get('RETROGRADE', False)
        self._orb.sun_color_rgb = self.config['ORB_PROPERTIES']['SUN_COLOR']
        self._orb.moon_color_rgb = self.config['ORB_PROPERTIES']['MOON_COLOR']


        # Realtime keogram
        self._keogram_gen = KeogramGenerator(
            self.config,
        )
        self._keogram_gen.angle = self.config.get('KEOGRAM_ANGLE', 0.0)
        self._keogram_gen.h_scale_factor = self.config.get('KEOGRAM_H_SCALE', 100)
        self._keogram_gen.v_scale_factor = self.config.get('KEOGRAM_V_SCALE', 33)
        # realtime keogram cropping does not currently work because this function is performed in
        # finalize() which is not utilized for the realtime keogram
        self._keogram_gen.crop_top = self.config.get('KEOGRAM_CROP_TOP', 0)
        self._keogram_gen.crop_bottom = self.config.get('KEOGRAM_CROP_BOTTOM', 0)
        self._keogram_gen.x_offset = 0  # reset
        self._keogram_gen.y_offset = 0  # reset
        self._keogram_gen.label = self.config.get('REALTIME_KEOGRAM', {}).get('LABEL', False)


        base_path  = Path(__file__).parent
        self.font_path  = base_path.joinpath('fonts')


        varlib_folder = self.config.get('VARLIB_FOLDER', '/var/lib/indi-allsky')
        self.varlib_folder_p = Path(varlib_folder)


        self._keogram_store_tmpl = 'realtime_keogram_store_ccd{0:d}.npy'
        self._keogram_store_p = None
        self._keogram_store_metadata_tmpl = 'realtime_keogram_store_ccd{0:d}_metadata.npy'
        self._keogram_store_metadata_p = None


    @property
    def image(self):
        return self._image

    @image.setter
    def image(self, new_image):
        self._image = new_image


    @property
    def shape(self):
        return self.image.shape

    @shape.setter
    def shape(self, *args):
        pass  # read only


    @property
    def max_bit_depth(self):
        return self._max_bit_depth

    @max_bit_depth.setter
    def max_bit_depth(self, new_max_bit_depth):
        self._max_bit_depth = int(new_max_bit_depth)


    @property
    def libcamera_raw(self):
        return self._libcamera_raw

    @libcamera_raw.setter
    def libcamera_raw(self, new_libcamera_raw):
        self._libcamera_raw = bool(new_libcamera_raw)


    @property
    def text_color_rgb(self):
        return self._text_color_rgb

    @text_color_rgb.setter
    def text_color_rgb(self, x):
        if len(x) != 3:
            logger.error('Color format error')
            return

        self._text_color_rgb = [int(x[0]), int(x[1]), int(x[2])]


    @property
    def text_color_bgr(self):
        return [self._text_color_rgb[2], self._text_color_rgb[1], self._text_color_rgb[0]]  # reversed

    @text_color_bgr.setter
    def text_color_bgr(self, x):
        if len(x) != 3:
            logger.error('Color format error')
            return

        self._text_color_rgb = [int(x[2]), int(x[1]), int(x[0])]  # reversed


    @property
    def text_xy(self):
        return self._text_xy

    @text_xy.setter
    def text_xy(self, xy):
        if len(xy) != 2:
            logger.error('Text coordinate error')
            return


        x = int(xy[0])
        y = int(xy[1])


        # Preview measurements can be requested before a source image is
        # assigned. Preserve unresolved negative offsets until dimensions are
        # available; normal capture processing continues to use the image size.
        if self.image is not None:
            height, width = self.image.shape[:2]
        elif self.label_position_image_dimensions:
            width, height = self.label_position_image_dimensions
        else:
            self._text_xy = [x, y]
            return

        if x < 0:
            # negative X values would start from the right side
            x = width + x  # x is negative

        if y < 0:
            # negative Y values would start from the bottom
            y = height + y  # y is negative


        #logger.info('New XY: %d, %d', x, y)
        self._text_xy = [x, y]


    @property
    def text_anchor_pillow(self):
        return self._text_anchor_pillow

    @text_anchor_pillow.setter
    def text_anchor_pillow(self, new_anchor):
        self._text_anchor_pillow = str(new_anchor)


    @property
    def text_size_pillow(self):
        return self._text_size_pillow

    @text_size_pillow.setter
    def text_size_pillow(self, new_size):
        self._text_size_pillow = int(new_size)

    @property
    def text_font_height(self):
        return self._text_font_height

    @text_font_height.setter
    def text_font_height(self, new_height):
        self._text_font_height = int(new_height)


    @property
    def realtime_keogram_data(self):
        return self._keogram_gen.keogram_data

    @realtime_keogram_data.setter
    def realtime_keogram_data(self, new_data):
        self._keogram_gen.keogram_data = new_data


    @property
    def realtime_keogram_timestamps(self):
        return self._keogram_gen.timestamps

    @realtime_keogram_timestamps.setter
    def realtime_keogram_timestamps(self, new_timestamps):
        self._keogram_gen.timestamps = list(new_timestamps)


    @property
    def realtime_keogram_trimmed(self):
        return self._keogram_gen.trimEdges(self.realtime_keogram_data)


    @property
    def astrometric_data(self):
        return self._astrometric_data


    @property
    def camera_sqm_raw_mag(self):
        return self._camera_sqm_raw_mag


    def post_init(self):
        # binning_av needs to be populated before running this

        self._detection_mask_dict = self._load_detection_mask()
        self._adu_mask_dict = self._detection_mask_dict  # reuse detection mask for ADU mask (if defined)

        self._sqm = IndiAllskySqm(self.config, self.exposure_av, self.gain_av, self.binning_av, mask=self._detection_mask_dict)
        if self.config.get('DETECT_STARS_METHOD', 'template') == 'sep':
            # imported on demand: sep is unavailable on some legacy platforms
            from .starsSep import IndiAllSkyStarsSEP
            self._stars_detect = IndiAllSkyStarsSEP(self.config, mask=self._detection_mask_dict)
        else:
            self._stars_detect = IndiAllSkyStars(self.config, mask=self._detection_mask_dict)

        self._lineDetect = IndiAllskyDetectLines(self.config, mask=self._detection_mask_dict)
        self._draw = IndiAllSkyDraw(self.config, mask=self._detection_mask_dict)

        self._stacker = IndiAllskyStacker(self.config, mask=self._detection_mask_dict)
        self._stacker.detection_sigma = self.config.get('IMAGE_ALIGN_DETECTSIGMA', 5)
        self._stacker.max_control_points = self.config.get('IMAGE_ALIGN_POINTS', 50)
        self._stacker.min_area = self.config.get('IMAGE_ALIGN_SOURCEMINAREA', 10)

        if self.config['IMAGE_STRETCH'].get('CLASSNAME'):
            stretch_class = getattr(stretch_classes, self.config['IMAGE_STRETCH']['CLASSNAME'])
            self._stretch_o = stretch_class(self.config, mask=self._detection_mask_dict)
        else:
            self._stretch_o = None


    def _check_astro_darkness(self):
        astro_darkness = self.astro_av[constants.ASTRO_SUN_ALT] <= -18.0

        if astro_darkness != self.astro_darkness:
            self.astro_darkness = astro_darkness


            if astro_darkness:
                # Astronomical Darkness
                pass
            else:
                # Day
                if not self.config.get('CAMERA_SQM', {}).get('ENABLE_DAY'):
                    # Reset these values when not in astronomical darkness
                    self._camera_sqm_raw_mag = 0.0

                    with self.sensors_user_av.get_lock():
                        self.sensors_user_av[constants.SENSOR_USER_CAMERA_SQM_MAG] = 0.0
                        self.sensors_user_av[constants.SENSOR_USER_CAMERA_SQM_ADU] = 0.0


    def add(
        self,
        filename,
        exposure,
        gain,
        binning,
        exp_date,
        exp_elapsed,
        camera,
        detected_camera_name=None,
    ):
        """Ingest one capture and retain its authoritative device identity."""
        if isinstance(self._detection_mask_dict, type(None)):
            # binning_av needs to be populated before running this
            self.post_init()


        self._check_astro_darkness()


        #logger.info('Processing %s, exposure: %0.6f, gain, %0.3f, binning: %d', str(filename), exposure, gain, binning)

        if self.night_av[constants.NIGHT_MOONMODE] and not self.config.get('IMAGE_STACK_MOONMODE'):
            # disable stacking during moonmode
            self.image_list.clear()
        elif not self.night_av[constants.NIGHT_NIGHT] and not self.config.get('IMAGE_STACK_DAY'):
            # disable stacking during daytime
            self.image_list.clear()
        else:
            if self.stack_count > 1 and not self.night_av[constants.NIGHT_NIGHT] and self.config.get('IMAGE_STACK_DAY'):
                logger.warning('DAYTIME STACKING IS ENABLED')

            # just in case the array grows beyond the desired size
            while len(self.image_list) >= self.stack_count:
                self.image_list.pop()


        i_ref = self._add(
            filename,
            exposure,
            gain,
            binning,
            exp_date,
            exp_elapsed,
            camera,
            detected_camera_name=detected_camera_name,
        )

        self.image_list.insert(0, i_ref)  # new image is first in list

        return i_ref


    def _add(
        self,
        filename,
        exposure,
        gain,
        binning,
        exp_date,
        exp_elapsed,
        camera,
        detected_camera_name=None,
    ):
        """Decode one capture into ImageData without updating the stack."""
        from astropy.io import fits

        filename_p = Path(filename)


        # clear old data as soon as possible
        self.image = None


        image_size = filename_p.stat().st_size


        # update keogram store path
        if isinstance(self._keogram_store_p, type(None)):
            self._keogram_store_p = self.varlib_folder_p.joinpath(self._keogram_store_tmpl.format(camera.id))
            self._keogram_store_metadata_p = self.varlib_folder_p.joinpath(self._keogram_store_metadata_tmpl.format(camera.id))


        filename_str = str(filename_p)
        if filename_str.endswith(('.fit', '.fits', '.fit.gz', 'fits.gz')):
            image_type = 'FITS'
        elif filename_str.endswith('.dng'):
            image_type = 'DNG'
        elif filename_str.endswith(('.jpg', '.jpeg')):
            image_type = 'JPEG'
        elif filename_str.endswith('.png'):
            image_type = 'PNG'
        else:
            raise Exception('Unsupported image format: {0:s}'.format(filename_str))


        ### Open file
        if image_type == 'FITS':
            try:
                hdulist = fits.open(filename_p)
            except OSError as e:
                raise BadImage(str(e)) from e

            #logger.info('Initial HDU Header = %s', pformat(hdulist[0].header))
            image_bitpix = int(hdulist[0].header['BITPIX'])
            image_bayerpat = hdulist[0].header.get('BAYERPAT')
            image_xbayroff = int(hdulist[0].header.get('XBAYROFF', 0))
            image_ybayroff = int(hdulist[0].header.get('YBAYROFF', 0))
            image_roworder = str(hdulist[0].header.get('ROWORDER', 'unset'))

            # older versions of indi (<= 2.0.6) do not allow focal lengths lower than 10mm
            # so we are just going to set this manually
            aperture = camera.lensFocalLength / camera.lensFocalRatio
            hdulist[0].header['FOCALLEN'] = round(camera.lensFocalLength, 2)
            hdulist[0].header['APTDIA'] = round(aperture, 2)


            if isinstance(hdulist[0].header.get('EXPTIME'), type(None)):
                logger.warning('FITS exposure is not populated')
                hdulist[0].header['EXPTIME'] = float(exposure)

            # in case a driver does not populate this info (libcamera)
            if isinstance(hdulist[0].header.get('GAIN'), type(None)):
                logger.warning('FITS gain is not populated')
                hdulist[0].header['GAIN'] = float(gain)
        elif image_type == 'JPEG':
            ### OpenCV
            #data = cv2.imread(str(filename_p), cv2.IMREAD_UNCHANGED)

            #if isinstance(data, type(None)):
            #    raise BadImage('Bad jpeg image')

            #if len(data.shape) == 3:
            #    data = cv2.cvtColor(data, cv2.COLOR_BGR2RGB)  # opencv returns BGR


            ### pillow
            #import PIL

            #try:
            #    with Image.open(str(filename_p)) as img:
            #        data = numpy.array(img)  # pillow returns RGB
            #except PIL.UnidentifiedImageError:
            #    raise BadImage('Bad jpeg image')


            ### simplejpeg
            import simplejpeg

            try:
                with io.open(str(filename_p), 'rb') as f_img:
                    data = simplejpeg.decode_jpeg(f_img.read(), colorspace='RGB')
            except ValueError as e:
                raise BadImage('Bad jpeg image - {0:s}'.format(str(e)))


            if len(data.shape) == 3:
                # swap axes for FITS
                data = numpy.swapaxes(data, 1, 0)
                data = numpy.swapaxes(data, 2, 0)


            image_bitpix = 8
            image_bayerpat = None
            image_xbayroff = 0
            image_ybayroff = 0
            image_roworder = 'na'

            # create a new fits container
            hdu = fits.PrimaryHDU(data)
            hdulist = fits.HDUList([hdu])

            hdu.update_header()  # populates BITPIX, NAXIS, etc

            hdulist[0].header['IMAGETYP'] = 'Light Frame'
            hdulist[0].header['INSTRUME'] = 'jpg'
            hdulist[0].header['EXPTIME'] = float(exposure)
            hdulist[0].header['XBINNING'] = int(binning)
            hdulist[0].header['YBINNING'] = int(binning)
            hdulist[0].header['GAIN'] = float(gain)
            hdulist[0].header['CCD-TEMP'] = self.sensors_temp_av[constants.SENSOR_TEMP_CCD_TEMP]
            hdulist[0].header['DATE-OBS'] = exp_date.isoformat()
            #hdulist[0].header['BITPIX'] = 8


            if self.config.get('PRIVACY_MODE'):
                hdulist[0].header['SITELAT'] = float(round(self.position_av[constants.POSITION_LATITUDE]))
                hdulist[0].header['SITELONG'] = float(round(self.position_av[constants.POSITION_LONGITUDE]))
                hdulist[0].header['RA'] = float(int(self.position_av[constants.POSITION_RA]))
                hdulist[0].header['DEC'] = float(int(self.position_av[constants.POSITION_DEC]))
            else:
                hdulist[0].header['SITELAT'] = self.position_av[constants.POSITION_LATITUDE]
                hdulist[0].header['SITELONG'] = self.position_av[constants.POSITION_LONGITUDE]
                hdulist[0].header['RA'] = self.position_av[constants.POSITION_RA]
                hdulist[0].header['DEC'] = self.position_av[constants.POSITION_DEC]


            aperture = camera.lensFocalLength / camera.lensFocalRatio
            hdulist[0].header['FOCALLEN'] = round(camera.lensFocalLength, 2)
            hdulist[0].header['APTDIA'] = round(aperture, 2)


            if camera.owner:
                hdulist[0].header['ORIGIN'] = camera.owner

        elif image_type == 'PNG':
            # PNGs may be 16-bit, use OpenCV
            data = cv2.imread(str(filename_p), cv2.IMREAD_UNCHANGED)

            if isinstance(data, type(None)):
                raise BadImage('Bad png image')


            if len(data.shape) == 3:
                if data.shape[2] == 4:
                    # remove alpha channel
                    data = data[:, :, :3]

                data = cv2.cvtColor(data, cv2.COLOR_BGR2RGB)  # opencv returns BGR

                # swap axes for FITS
                data = numpy.swapaxes(data, 1, 0)
                data = numpy.swapaxes(data, 2, 0)


            image_bitpix = 8
            image_bayerpat = None
            image_xbayroff = 0
            image_ybayroff = 0
            image_roworder = 'na'

            # create a new fits container
            hdu = fits.PrimaryHDU(data)
            hdulist = fits.HDUList([hdu])

            hdu.update_header()  # populates BITPIX, NAXIS, etc

            hdulist[0].header['IMAGETYP'] = 'Light Frame'
            hdulist[0].header['INSTRUME'] = 'png'
            hdulist[0].header['EXPTIME'] = float(exposure)
            hdulist[0].header['XBINNING'] = int(binning)
            hdulist[0].header['YBINNING'] = int(binning)
            hdulist[0].header['GAIN'] = float(gain)
            hdulist[0].header['CCD-TEMP'] = self.sensors_temp_av[constants.SENSOR_TEMP_CCD_TEMP]
            hdulist[0].header['DATE-OBS'] = exp_date.isoformat()
            #hdulist[0].header['BITPIX'] = 8


            if self.config.get('PRIVACY_MODE'):
                hdulist[0].header['SITELAT'] = float(round(self.position_av[constants.POSITION_LATITUDE]))
                hdulist[0].header['SITELONG'] = float(round(self.position_av[constants.POSITION_LONGITUDE]))
                hdulist[0].header['RA'] = float(int(self.position_av[constants.POSITION_RA]))
                hdulist[0].header['DEC'] = float(int(self.position_av[constants.POSITION_DEC]))
            else:
                hdulist[0].header['SITELAT'] = self.position_av[constants.POSITION_LATITUDE]
                hdulist[0].header['SITELONG'] = self.position_av[constants.POSITION_LONGITUDE]
                hdulist[0].header['RA'] = self.position_av[constants.POSITION_RA]
                hdulist[0].header['DEC'] = self.position_av[constants.POSITION_DEC]


            aperture = camera.lensFocalLength / camera.lensFocalRatio
            hdulist[0].header['FOCALLEN'] = round(camera.lensFocalLength, 2)
            hdulist[0].header['APTDIA'] = round(aperture, 2)


            if camera.owner:
                hdulist[0].header['ORIGIN'] = camera.owner

        elif image_type == 'DNG':
            try:
                import rawpy  # lazy import to avoid OpenMP initialization before fork
            except ImportError as e:
                raise Exception('*** rawpy module not available ***') from e

            # DNG raw
            try:
                raw = rawpy.imread(str(filename_p))
            except rawpy._rawpy.LibRawIOError as e:
                raise BadImage(str(e)) from e

            data = raw.raw_image


            # create a new fits container
            hdu = fits.PrimaryHDU(data)
            hdulist = fits.HDUList([hdu])

            hdu.update_header()  # populates BITPIX, NAXIS, etc

            hdulist[0].header['IMAGETYP'] = 'Light Frame'
            hdulist[0].header['INSTRUME'] = 'libcamera'
            hdulist[0].header['EXPTIME'] = float(exposure)
            hdulist[0].header['XBINNING'] = int(binning)
            hdulist[0].header['YBINNING'] = int(binning)
            hdulist[0].header['GAIN'] = float(gain)
            hdulist[0].header['CCD-TEMP'] = self.sensors_temp_av[constants.SENSOR_TEMP_CCD_TEMP]
            hdulist[0].header['DATE-OBS'] = exp_date.isoformat()
            #hdulist[0].header['BITPIX'] = 16


            if self.config.get('PRIVACY_MODE'):
                hdulist[0].header['SITELAT'] = float(round(self.position_av[constants.POSITION_LATITUDE]))
                hdulist[0].header['SITELONG'] = float(round(self.position_av[constants.POSITION_LONGITUDE]))
                hdulist[0].header['RA'] = float(int(self.position_av[constants.POSITION_RA]))
                hdulist[0].header['DEC'] = float(int(self.position_av[constants.POSITION_DEC]))
            else:
                hdulist[0].header['SITELAT'] = self.position_av[constants.POSITION_LATITUDE]
                hdulist[0].header['SITELONG'] = self.position_av[constants.POSITION_LONGITUDE]
                hdulist[0].header['RA'] = self.position_av[constants.POSITION_RA]
                hdulist[0].header['DEC'] = self.position_av[constants.POSITION_DEC]


            aperture = camera.lensFocalLength / camera.lensFocalRatio
            hdulist[0].header['FOCALLEN'] = round(camera.lensFocalLength, 2)
            hdulist[0].header['APTDIA'] = round(aperture, 2)


            if camera.owner:
                hdulist[0].header['ORIGIN'] = camera.owner


            if not isinstance(raw.raw_pattern, type(None)):
                # Automatically detect bayer pattern

                #logger.info('Pattern: %s', str(raw.raw_pattern))
                #logger.info('Desc: %s', str(raw.color_desc))

                try:
                    dng_cfa_pattern = ''.join([chr(raw.color_desc[i]) for i in raw.raw_pattern.flatten()])
                    dng_cfa = constants.CFA_STR_MAP[dng_cfa_pattern]  # map to cv2 constant
                except IndexError:
                    # this can happen on monochrome cameras
                    # raw_pattern GMYC - color_desc [6]
                    dng_cfa = None
            else:
                dng_cfa = None


            if self.config.get('CFA_PATTERN'):
                hdulist[0].header['BAYERPAT'] = self.config['CFA_PATTERN']
                hdulist[0].header['XBAYROFF'] = 0
                hdulist[0].header['YBAYROFF'] = 0
            elif dng_cfa:
                hdulist[0].header['BAYERPAT'] = constants.CFA_MAP_STR[dng_cfa]
                hdulist[0].header['XBAYROFF'] = 0
                hdulist[0].header['YBAYROFF'] = 0
            elif camera.cfa:
                hdulist[0].header['BAYERPAT'] = constants.CFA_MAP_STR[camera.cfa]
                hdulist[0].header['XBAYROFF'] = 0
                hdulist[0].header['YBAYROFF'] = 0


            image_bitpix = hdulist[0].header['BITPIX']
            image_bayerpat = hdulist[0].header.get('BAYERPAT')
            image_xbayroff = 0
            image_ybayroff = 0
            image_roworder = 'na'

        else:
            raise Exception('Unsupported image type: {0:s}'.format(image_type))


        # Override these
        hdulist[0].header['OBJECT'] = 'AllSky'
        hdulist[0].header['TELESCOP'] = 'indi-allsky'


        # Add headers from config
        fitsheaders = self.config.get('FITSHEADERS', [])
        for header in fitsheaders:
            try:
                k = str(header[0]).upper()
                v = str(header[1])
            except IndexError:
                logger.error('Invalid header information')
                continue

            if not k:
                # skipping empty values
                continue

            if not v:
                # skipping empty values
                continue

            hdulist[0].header[k] = v


        #logger.info('Final HDU Header = %s', pformat(hdulist[0].header))


        logger.info(
            'Image data - size: %0.1f MB, bits: %d, cfa: %s, offsets: X %d, Y %d, row order: %s',
            image_size / 1024 / 1024,
            image_bitpix,
            str(image_bayerpat),
            image_xbayroff,
            image_ybayroff,
            image_roworder,
        )


        dayDate = self._dateCalcs.calcDayDate(exp_date)


        if self.night_av[constants.NIGHT_NIGHT]:
            target_adu = self.config['TARGET_ADU']
        else:
            target_adu = self.config['TARGET_ADU_DAY']


        i_ref = ImageData(
            self.config,
            hdulist,
            exposure,
            gain,
            binning,
            exp_date,
            exp_elapsed,
            dayDate,
            camera.id,
            camera.name,
            camera.uuid,
            str(camera.owner),
            str(camera.location),
            image_bitpix,
            image_bayerpat,
            target_adu,
            detected_camera_name=detected_camera_name,
        )


        detected_bit_depth = i_ref.detected_bit_depth

        config_ccd_bit_depth = self.config.get('CCD_BIT_DEPTH', 0)
        if config_ccd_bit_depth:
            if detected_bit_depth != config_ccd_bit_depth:
                logger.warning('*** DETECTED BIT DEPTH (%d) IS DIFFERENT FROM CONFIGURED BIT DEPTH (%d) ***', detected_bit_depth, config_ccd_bit_depth)

            logger.info('Overriding bit depth to %d bits', config_ccd_bit_depth)
            self.max_bit_depth = config_ccd_bit_depth

        else:
            if detected_bit_depth > self.max_bit_depth:
                logger.warning('Updated default bit depth: %d', detected_bit_depth)
                self.max_bit_depth = detected_bit_depth


        # indi_pylibcamera specific stuff
        # read this before it is overriden with the customer FITSHEADERS below
        instrume_header = hdulist[0].header.get('INSTRUME', '')
        if instrume_header == 'indi_pylibcamera':
            # OFFSET_0, _1, _2, _3 are the SensorBlackLevels metadata from libcamera
            i_ref.libcamera_black_level = int(hdulist[0].header.get('OFFSET_0', 0))


        # aurora and smoke data
        camera_data = camera.data
        if camera_data:
            i_ref.kpindex = float(camera_data.get('KPINDEX_CURRENT', 0.0))
            i_ref.ovation_max = int(camera_data.get('OVATION_MAX', 0))
            i_ref.aurora_mag_bt = float(camera_data.get('AURORA_MAG_BT', 0.0))
            i_ref.aurora_mag_gsm_bz = float(camera_data.get('AURORA_MAG_GSM_BZ', 0.0))
            i_ref.aurora_plasma_density = float(camera_data.get('AURORA_PLASMA_DENSITY', 0.0))
            i_ref.aurora_plasma_speed = float(camera_data.get('AURORA_PLASMA_SPEED', 0.0))
            i_ref.aurora_plasma_temp = int(camera_data.get('AURORA_PLASMA_TEMP', 0))
            i_ref.aurora_n_hemi_gw = int(camera_data.get('AURORA_N_HEMI_GW', 0))
            i_ref.aurora_s_hemi_gw = int(camera_data.get('AURORA_S_HEMI_GW', 0))

            try:
                i_ref.smoke_rating = int(camera_data.get('SMOKE_RATING', constants.SMOKE_RATING_NODATA))
            except ValueError:
                # fix legacy values (str) until updated
                pass
            except TypeError:
                # fix legacy values (str) until updated
                pass


        return i_ref


    def debayer(self):
        i_ref = self.getLatestImage()

        i_ref.opencv_data = self._debayer(i_ref)


    def _debayer(self, i_ref):
        data = i_ref.hdulist[0].data

        if i_ref.image_bitpix in (8, 16):
            pass
        elif i_ref.image_bitpix == -32:  # float32
            logger.info('Scaling float32 data to uint16')

            ### cutoff lower range
            data[data < 0] = 0.0

            ### cutoff upper range
            data[data > 65535] = 65535.0

            ### cast to uint16 for pretty pictures
            data = data.astype(numpy.uint16)
            i_ref.hdulist[0].data = data

            i_ref.image_bitpix = 16
        elif i_ref.image_bitpix == 32:  # uint32
            logger.info('Scaling uint32 data to uint16')

            ### cutoff upper range
            data[data > 65535] = 65535

            ### cast to uint16 for pretty pictures
            data = data.astype(numpy.uint16)
            i_ref.hdulist[0].data = data

            i_ref.image_bitpix = 16
        else:
            raise Exception('Unsupported bit format: {0:d}'.format(i_ref.image_bitpix))


        if not len(data.shape) == 2:
            # data is already RGB(fits)
            data = numpy.swapaxes(data, 0, 2)
            data = numpy.swapaxes(data, 0, 1)

            return cv2.cvtColor(data, cv2.COLOR_RGB2BGR)


        ### now we reach the debayer stage
        if self.config.get('CFA_PATTERN'):
            # override detected bayer pattern
            logger.warning('Overriding CFA pattern: %s', self.config['CFA_PATTERN'])
            image_bayerpat = self.config['CFA_PATTERN']
        else:
            image_bayerpat = i_ref.image_bayerpat


        if not image_bayerpat:
            # assume mono data
            logger.warning('No bayer pattern detected')
            return data


        if self.config.get('NIGHT_GRAYSCALE') and self.night_av[constants.NIGHT_NIGHT]:
            debayer_algorithm = self.__cfa_gray_map[image_bayerpat]
        elif self.config.get('DAYTIME_GRAYSCALE') and not self.night_av[constants.NIGHT_NIGHT]:
            debayer_algorithm = self.__cfa_gray_map[image_bayerpat]
        else:
            debayer_algorithm = self.__cfa_bgr_map[image_bayerpat]


        return cv2.cvtColor(data, debayer_algorithm)


    def getLatestImage(self):
        return self.image_list[0]


    def _set_asi676mc_repair_result(
        self,
        i_ref,
        status,
        reason=None,
        signature_before=None,
        signature_after=None,
        timing=None,
    ):
        """Attach JSON-safe ASI676MC audit metadata to one image."""
        i_ref.asi676mc_repair_result = asi676mc.audit_metadata(
            status,
            reason=reason,
            signature_before=signature_before,
            signature_after=signature_after,
            timing=timing,
        )

        # Skips and failed validation are safe but require attention: the
        # original frame continues without repair.  Reuse indi-allsky's
        # notification de-duplication so an incompatible capture stream does
        # not generate a notice for every exposure.
        if status in ('skipped', 'validation_failed'):
            self._notify_asi676mc_issue(status, reason)

        return status == 'repaired'


    def _notify_asi676mc_issue(self, status, reason=None):
        """Create a rate-limited notification for an actionable outcome."""
        if status == 'validation_failed':
            item = 'Asi676mcRepairFailed'
            notification = (
                'ASI676MC purple-frame repair failed. The original frame was '
                'kept unchanged and left out of standard timelapses. Open '
                'Tools > Fix ASI676MC purple frames and calibrate again.'
            )
        elif status == 'skipped':
            item = 'Asi676mcRepairSkipped'
            notification = (
                'ASI676MC purple-frame handling was skipped: {0}. The frame '
                'was kept unchanged. If this repeats, check that the camera '
                'uses RAW16, 1x1 binning, and RGGB in Image Settings.'
            ).format(str(reason or 'no reason was recorded'))
        else:
            return

        try:
            self._miscDb.addNotification(
                NotificationCategory.CAMERA,
                item,
                notification,
                expire=timedelta(hours=2),
            )
        except Exception:
            # A monitoring convenience must never stop the image worker or
            # change the conservative retain/exclude behavior above.
            logger.exception(
                'Unable to create ASI676MC %s notification',
                status,
            )


    def correct_asi676mc_frame(self, i_ref):
        """Detect or repair one eligible ASI676MC RAW16 frame in place."""
        repair_config = self.config.get('IMAGE_ASI676MC_REPAIR', {})
        if not repair_config.get('ENABLE', False):
            return False

        if not asi676mc.camera_name_matches(i_ref.detected_camera_name):
            logger.debug(
                'ASI676MC frame repair skipped for camera: %s',
                i_ref.detected_camera_name or 'unset capture identity',
            )
            return False

        if i_ref.binning != 1:
            reason = 'binning {0:d} is not supported'.format(i_ref.binning)
            logger.warning(
                'ASI676MC frame repair skipped: %s',
                reason,
            )
            return self._set_asi676mc_repair_result(i_ref, 'skipped', reason=reason)

        bayer_pattern = str(i_ref.image_bayerpat or '').upper()
        if bayer_pattern != 'RGGB':
            reason = 'expected RGGB data, got {0:s}'.format(bayer_pattern or 'unset')
            logger.warning(
                'ASI676MC frame repair skipped: %s',
                reason,
            )
            return self._set_asi676mc_repair_result(i_ref, 'skipped', reason=reason)

        try:
            x_bayer_offset_raw = float(
                i_ref.hdulist[0].header.get('XBAYROFF', 0)
            )
            y_bayer_offset_raw = float(
                i_ref.hdulist[0].header.get('YBAYROFF', 0)
            )
            if (
                not math.isfinite(x_bayer_offset_raw)
                or not math.isfinite(y_bayer_offset_raw)
                or not x_bayer_offset_raw.is_integer()
                or not y_bayer_offset_raw.is_integer()
            ):
                raise ValueError
            x_bayer_offset = int(x_bayer_offset_raw)
            y_bayer_offset = int(y_bayer_offset_raw)
        except (TypeError, ValueError, OverflowError):
            reason = 'invalid Bayer-offset metadata'
            logger.warning(
                'ASI676MC frame repair skipped: %s',
                reason,
            )
            return self._set_asi676mc_repair_result(
                i_ref,
                'skipped',
                reason=reason,
            )
        if x_bayer_offset or y_bayer_offset:
            reason = 'unsupported Bayer offsets X {0:d}, Y {1:d}'.format(
                x_bayer_offset,
                y_bayer_offset,
            )
            logger.warning(
                'ASI676MC frame repair skipped: %s',
                reason,
            )
            return self._set_asi676mc_repair_result(i_ref, 'skipped', reason=reason)

        # Missing settings inherit the conservative new-installation default:
        # detect, flag, and exclude failures without changing their pixels.
        # An explicit False in an existing configuration remains authoritative.
        if repair_config.get('EXCLUDE_ONLY', True):
            try:
                result = asi676mc.detect_frame(
                    i_ref.hdulist[0].data,
                    repair_config,
                )
            except (TypeError, ValueError) as e:
                reason = str(e)
                logger.error('ASI676MC purple-frame detection skipped: %s', reason)
                return self._set_asi676mc_repair_result(i_ref, 'skipped', reason=reason)

            signature_before = result['signature']
            timing = result['timing']
            if result['is_bad']:
                logger.warning(
                    'ASI676MC purple-frame failure detected; original frame retained '
                    'and excluded from standard timelapses '
                    '(purple ratio: %0.3f, red-side ratio: %0.3f, '
                    'blue-side ratio: %0.3f, detection: %0.3f ms, total: %0.3f ms)',
                    signature_before['purple_ratio'],
                    signature_before['red_side_ratio'],
                    signature_before['blue_side_ratio'],
                    timing['detection_s'] * 1000,
                    timing['total_s'] * 1000,
                )
                return self._set_asi676mc_repair_result(
                    i_ref,
                    'excluded',
                    reason='exclude-only mode retained the detected purple frame',
                    signature_before=signature_before,
                    timing=timing,
                )

            log_method = (
                logger.info
                if repair_config.get('LOG_EVERY_FRAME', False)
                else logger.debug
            )
            log_method(
                'ASI676MC purple-frame check: normal '
                '(purple ratio: %0.3f, red-side ratio: %0.3f, '
                'blue-side ratio: %0.3f, detection: %0.3f ms, total: %0.3f ms)',
                signature_before['purple_ratio'],
                signature_before['red_side_ratio'],
                signature_before['blue_side_ratio'],
                timing['detection_s'] * 1000,
                timing['total_s'] * 1000,
            )
            return self._set_asi676mc_repair_result(
                i_ref,
                'normal',
                signature_before=signature_before,
                timing=timing,
            )

        try:
            result = asi676mc.repair_if_needed(
                i_ref.hdulist[0].data,
                repair_config,
            )
        except (TypeError, ValueError) as e:
            reason = str(e)
            logger.error('ASI676MC frame repair skipped: %s', reason)
            return self._set_asi676mc_repair_result(i_ref, 'skipped', reason=reason)

        signature_before = result['signature_before']
        timing = result['timing']
        if result['validation_failed']:
            signature_after = result['signature_after']
            logger.error(
                'ASI676MC frame repair validation failed; original frame retained '
                '(purple ratio: %0.3f -> %0.3f, detection: %0.3f ms, '
                'repair/validation: %0.3f ms, total: %0.3f ms)',
                signature_before['purple_ratio'],
                signature_after['purple_ratio'],
                timing['detection_s'] * 1000,
                timing['repair_s'] * 1000,
                timing['total_s'] * 1000,
            )
            return self._set_asi676mc_repair_result(
                i_ref,
                'validation_failed',
                reason=result.get(
                    'validation_reason',
                    'post-repair validation failed',
                ),
                signature_before=signature_before,
                signature_after=signature_after,
                timing=timing,
            )

        if not result['repaired']:
            log_method = (
                logger.info
                if repair_config.get('LOG_EVERY_FRAME', False)
                else logger.debug
            )
            log_method(
                'ASI676MC frame repair check: normal '
                '(purple ratio: %0.3f, red-side ratio: %0.3f, blue-side ratio: %0.3f, '
                'detection: %0.3f ms, total: %0.3f ms)',
                signature_before['purple_ratio'],
                signature_before['red_side_ratio'],
                signature_before['blue_side_ratio'],
                timing['detection_s'] * 1000,
                timing['total_s'] * 1000,
            )
            return self._set_asi676mc_repair_result(
                i_ref,
                'normal',
                signature_before=signature_before,
                timing=timing,
            )

        signature_after = result['signature_after']
        i_ref.hdulist[0].header['ASI676FX'] = (
            True,
            'ASI676MC purple-frame repair applied',
        )
        logger.warning(
            'ASI676MC purple-frame failure repaired '
            '(purple ratio: %0.3f -> %0.3f, detection: %0.3f ms, '
            'repair/validation: %0.3f ms, total: %0.3f ms)',
            signature_before['purple_ratio'],
            signature_after['purple_ratio'],
            timing['detection_s'] * 1000,
            timing['repair_s'] * 1000,
            timing['total_s'] * 1000,
        )

        return self._set_asi676mc_repair_result(
            i_ref,
            'repaired',
            signature_before=signature_before,
            signature_after=signature_after,
            timing=timing,
        )


    def calibrate(self, libcamera_black_level=None):
        i_ref = self.getLatestImage()
        self._calibrate(i_ref, libcamera_black_level=libcamera_black_level)


    def _calibrate(self, i_ref, libcamera_black_level=None):
        # need this to be able to apply calibration frames to images other than the latest

        if not self.config.get('IMAGE_CALIBRATE_DARK', True):
            logger.warning('Dark frame calibration disabled')
            return


        if i_ref.calibrated:
            # already calibrated
            return


        try:
            calibrated_data = self._apply_calibration(i_ref)
            i_ref.hdulist[0].data = calibrated_data

            i_ref.calibrated = True
        except CalibrationNotFound:
            # only subtract dark level if dark frame is not found

            manual_offset = self.config.get('IMAGE_CALIBRATE_MANUAL_OFFSET', 0)

            if self.libcamera_raw:
                if libcamera_black_level:
                    black_level_scaled = int(libcamera_black_level) >> (16 - self.max_bit_depth)
                    logger.info('Black level (scaled): %d', black_level_scaled)

                    # use numpy to prevent underflows and handle CHW (3, H, W) arrays
                    data = i_ref.hdulist[0].data
                    black_level_val = data.dtype.type(max(0, black_level_scaled))
                    i_ref.hdulist[0].data = numpy.maximum(data, black_level_val) - black_level_val

                    i_ref.calibrated = True
            elif manual_offset:
                manual_offset_scaled = int(manual_offset) >> (16 - self.max_bit_depth)
                logger.info('Applying manual offset (scaled): %d', manual_offset_scaled)

                data = i_ref.hdulist[0].data
                manual_offset_val = data.dtype.type(max(0, manual_offset_scaled))
                i_ref.hdulist[0].data = numpy.maximum(data, manual_offset_val) - manual_offset_val


    @staticmethod
    def _light_frame_origin(i_ref):
        """Return the sensor position the camera currently captures."""
        camera = db.session.get(IndiAllSkyDbCameraTable, i_ref.camera_id)
        if camera is None:
            return None
        return capability_origin(CameraCapabilities.from_camera(camera))


    def _apply_calibration(self, i_ref):
        data = i_ref.hdulist[0].data
        origin = self._light_frame_origin(i_ref)
        bpm = None

        if self.config.get('IMAGE_CALIBRATE_BPM'):
            # Preserve the existing gain/exposure priorities, then choose the
            # closest available temperature in either direction.
            current_temperature = self.sensors_temp_av[constants.SENSOR_TEMP_CCD_TEMP]
            logger.info('Searching for bad pixel map: gain %0.3f, exposure >= %0.1f, closest to %0.1fc', i_ref.gain, i_ref.exposure, current_temperature)
            bpm_query = IndiAllSkyDbBadPixelMapTable.query\
                .filter(IndiAllSkyDbBadPixelMapTable.camera_id == i_ref.camera_id)\
                .filter(IndiAllSkyDbBadPixelMapTable.active == sa_true())\
                .filter(IndiAllSkyDbBadPixelMapTable.bitdepth == i_ref.image_bitpix)\
                .filter(IndiAllSkyDbBadPixelMapTable.binmode == i_ref.binning)\
                .filter(IndiAllSkyDbBadPixelMapTable.gain >= i_ref.gain)\
                .filter(IndiAllSkyDbBadPixelMapTable.exposure >= i_ref.exposure)\
                .order_by(*_calibration_frame_order(
                    IndiAllSkyDbBadPixelMapTable,
                    current_temperature,
                ))

            p_bpm, bpm = _usable_calibration_frame(
                bpm_query, IndiAllSkyDbBadPixelMapTable, data.shape, origin,
            )

            if p_bpm:
                logger.info('Matched bad pixel map: %s', p_bpm)
            else:
                logger.warning(
                    'Bad Pixel Map not found: ccd%d %dbit %0.6fs gain %0.3f bin %d %0.2fc',
                    i_ref.camera_id,
                    i_ref.image_bitpix,
                    float(i_ref.exposure),
                    i_ref.gain,
                    i_ref.binning,
                    current_temperature,
                )


        # Preserve the existing gain/exposure priorities, then choose the
        # closest available temperature in either direction.
        current_temperature = self.sensors_temp_av[constants.SENSOR_TEMP_CCD_TEMP]
        logger.info('Searching for dark frame: gain %0.3f, exposure >= %0.1f, closest to %0.1fc', i_ref.gain, i_ref.exposure, current_temperature)
        dark_query = IndiAllSkyDbDarkFrameTable.query\
            .filter(IndiAllSkyDbDarkFrameTable.camera_id == i_ref.camera_id)\
            .filter(IndiAllSkyDbDarkFrameTable.active == sa_true())\
            .filter(IndiAllSkyDbDarkFrameTable.bitdepth == i_ref.image_bitpix)\
            .filter(IndiAllSkyDbDarkFrameTable.binmode == i_ref.binning)\
            .filter(IndiAllSkyDbDarkFrameTable.gain >= i_ref.gain)\
            .filter(IndiAllSkyDbDarkFrameTable.exposure >= i_ref.exposure)\
            .order_by(*_calibration_frame_order(
                IndiAllSkyDbDarkFrameTable,
                current_temperature,
            ))

        p_dark_frame, dark = _usable_calibration_frame(
            dark_query, IndiAllSkyDbDarkFrameTable, data.shape, origin,
        )

        if not p_dark_frame:
            logger.warning(
                'Dark not found: ccd%d %dbit %0.6fs gain %0.3f bin %d %0.2fc',
                i_ref.camera_id,
                i_ref.image_bitpix,
                float(i_ref.exposure),
                i_ref.gain,
                i_ref.binning,
                current_temperature,
            )

            raise CalibrationNotFound('Dark not found')


        logger.info('Matched dark: %s', p_dark_frame)


        if not isinstance(bpm, type(None)):
            # merge bad pixel map and dark
            master_dark = numpy.maximum(bpm, dark)
        else:
            master_dark = dark


        if data.dtype.type == numpy.float32:
            ### cv2 does not support float32
            data_calibrated = numpy.subtract(data, master_dark)

            # cutoff values less than 0
            data_calibrated[data_calibrated < 0] = 0
        elif data.dtype.type == numpy.uint32:
            ### cv2 does not support uint32
            # cast to float so we can deal with negative numbers
            data_calibrated = numpy.subtract(data.astype(numpy.float32), master_dark)

            # cutoff values less than 0
            data_calibrated[data_calibrated < 0] = 0

            data_calibrated = data_calibrated.astype(numpy.uint32)
        elif data.dtype.type == numpy.uint16:
            if self.config.get('IMAGE_CALIBRATE_FIX_HOLES'):
                hole_thold = self.config.get('IMAGE_CALIBRATE_HOLE_THOLD', 30)


                if len(data.shape) == 2:
                    ### mono/bayered
                    max_value = (2 ** self.max_bit_depth) - 1


                    i_ref.hole_mask = master_dark > int(max_value * (hole_thold / 100))

                else:
                    ### RGB (fits)
                    # there should never be a case where 16-bit RGB data is used
                    # no hole mask
                    pass


            data_calibrated = numpy.maximum(data, master_dark) - master_dark
        elif data.dtype.type == numpy.uint8:
            if self.config.get('IMAGE_CALIBRATE_FIX_HOLES'):
                hole_thold = self.config.get('IMAGE_CALIBRATE_HOLE_THOLD', 30)


                if len(master_dark.shape) == 2:
                    ### mono/bayered
                    i_ref.hole_mask = master_dark > int(255 * (hole_thold / 100))
                else:
                    ### RGB (fits)
                    # Convert to uint16 datatype to prevent overflows
                    #master_dark_16 = master_dark.astype(numpy.uint16)

                    #R, G, B = numpy.split(master_dark, 3, axis=0)
                    #i_ref.hole_mask = (R + G + B) > int(255 * (hole_thold / 100))

                    # each index is R, G, B
                    i_ref.hole_mask = numpy.maximum.reduce([master_dark[0], master_dark[1], master_dark[2]]) > int(255 * (hole_thold / 100))


            data_calibrated = numpy.maximum(data, master_dark) - master_dark
        else:
            # this should never happen
            raise CalibrationNotFound('Unknown image data type: {0:s}'.format(str(data.dtype.type)))


        return data_calibrated


    def fix_holes_early(self):
        if self.focus_mode:
            # disable processing in focus mode
            return

        i_ref = self.getLatestImage()

        if isinstance(i_ref.hole_mask, type(None)):
            #logger.info('No hole mask')
            return

        self._fix_holes_early(i_ref)


    def _fix_holes_early(self, i_ref):
        ### attempt to fix holes left by subtraction

        hole_count = i_ref.hole_mask.sum()
        #logger.info('Counted holes: %d', hole_count)


        if hole_count > 50000:
            logger.warning('Too many holes detected, dark frame may be invalid')
            return

        data = i_ref.hdulist[0].data


        holes_start = time.time()


        if len(data.shape) == 2:
            # mono/bayered
            ### using an offset of 2 because want the same color pixel for bayered data
            for y, x in numpy.argwhere(i_ref.hole_mask):
                try:
                    alt_value_1 = data[y - 2][x]
                except IndexError:
                    alt_value_1 = data[y + 2][x]

                try:
                    alt_value_2 = data[y][x - 2]
                except IndexError:
                    alt_value_2 = data[y][x + 2]


                data[y][x] = numpy.maximum(alt_value_1, alt_value_2)
        else:
            # RGB (fits)
            for y, x in numpy.argwhere(i_ref.hole_mask):
                try:
                    r_alt_value_1 = data[0][y - 2][x]
                    g_alt_value_1 = data[1][y - 2][x]
                    b_alt_value_1 = data[2][y - 2][x]
                except IndexError:
                    r_alt_value_1 = data[0][y + 2][x]
                    g_alt_value_1 = data[1][y + 2][x]
                    b_alt_value_1 = data[2][y + 2][x]

                try:
                    r_alt_value_2 = data[0][y][x - 2]
                    g_alt_value_2 = data[1][y][x - 2]
                    b_alt_value_2 = data[2][y][x - 2]
                except IndexError:
                    r_alt_value_2 = data[0][y][x + 2]
                    g_alt_value_2 = data[1][y][x + 2]
                    b_alt_value_2 = data[2][y][x + 2]


                data[0][y][x] = max(r_alt_value_1, r_alt_value_2)
                data[1][y][x] = max(g_alt_value_1, g_alt_value_2)
                data[2][y][x] = max(b_alt_value_1, b_alt_value_2)


        holes_elapsed_s = time.time() - holes_start
        logger.info('Fixed %d holes in %0.4f s', hole_count, holes_elapsed_s)


    def calculate_8bit_adu(self):
        i_ref = self.getLatestImage()

        return self._calculate_8bit_adu(i_ref)


    def _calculate_8bit_adu(self, i_ref):
        if isinstance(self._adu_mask_dict[i_ref.binning], type(None)):
            # Generate and cache the ADU mask when it is missing for this binning.
            self._generateAduMask(self.image, i_ref.binning)


        mask_dimensions = self._adu_mask_dict[i_ref.binning].shape[:2]
        image_dimensions = self.image.shape[:2]

        if mask_dimensions != image_dimensions:
            # This is a canary message.  The cv2.mean() call will fail below, as well as many other functions later.
            logger.error('Detection mask dimensions %dx%d do not match image %dx%d', mask_dimensions[1], mask_dimensions[0], image_dimensions[1], image_dimensions[0])

            self._miscDb.addNotification(
                NotificationCategory.MEDIA,
                'detection_mask',
                'Detection mask dimensions {0:d}x{1:d} do not match image {2:d}x{3:d}'.format(mask_dimensions[1], mask_dimensions[0], image_dimensions[1], image_dimensions[0]),
                expire=timedelta(minutes=15),
            )


        if len(self.image.shape) == 2:
            # mono
            adu = cv2.mean(src=self.image, mask=self._adu_mask_dict[i_ref.binning])[0]
        else:
            data_mono = cv2.cvtColor(self.image, cv2.COLOR_BGR2GRAY)
            adu = cv2.mean(src=data_mono, mask=self._adu_mask_dict[i_ref.binning])[0]


        if i_ref.image_bitpix == 8:
            # nothing to scale
            adu_8 = int(adu)
        elif i_ref.image_bitpix == 16:
            shift_factor = self.max_bit_depth - 8
            adu_8 = int(adu) >> shift_factor
        else:
            raise Exception('Unsupported bit depth')


        logger.info('ADU average: %0.1f (%d)', adu, adu_8)


        return adu_8


    def calculateJankySqm(self):
        i_ref = self.getLatestImage()

        if self.focus_mode:
            # disable processing in focus mode
            i_ref.sqm_value = 0
            return

        i_ref.sqm_value = self._sqm.jSqm(i_ref)


    def _calculateMagnitudeSqm(self, i_ref):
        mag_sqm, raw_mag, raw_adu = self._sqm.magnitudeSqm(i_ref)

        # cache value
        self._camera_sqm_raw_mag = raw_mag
        self._camera_sqm_raw_adu = raw_adu

        return mag_sqm, raw_mag, raw_adu


    def stack(self):
        # self.image is first populated by this method

        ### stacking is disabled during the day and moonmode in the add() method

        i_ref = self.getLatestImage()

        if self.focus_mode:
            # disable processing in focus mode
            self.image = i_ref.opencv_data
            return

        if asi676mc.excluded_from_downstream_measurements(
            i_ref.asi676mc_repair_result
        ):
            # Preserve the faulty rendered frame for diagnostics, but never
            # blend it into this or a later otherwise-normal timelapse frame.
            self.image = i_ref.opencv_data
            return


        stack_i_ref_list = list()
        for i in self.image_list:
            if isinstance(i, type(None)):
                continue
            if asi676mc.excluded_from_downstream_measurements(
                i.asi676mc_repair_result
            ):
                continue

            stack_i_ref_list.append(i)


        stack_list_len = len(stack_i_ref_list)
        assert stack_list_len > 0  # canary

        if stack_list_len == 1:
            # no reason to stack a single image
            self.image = i_ref.opencv_data
            return


        image_bitpix = i_ref.image_bitpix


        if image_bitpix == 16:
            numpy_type = numpy.uint16
        elif image_bitpix == 8:
            numpy_type = numpy.uint8
        else:
            raise Exception('Unknown bits per pixel')


        if self.config.get('IMAGE_STACK_ALIGN'):
            if i_ref.exposure > self.registration_exposure_thresh:
                # only perform registration once the exposure exceeds 5 seconds

                stack_i_ref_list = list(filter(lambda x: x.exposure > self.registration_exposure_thresh, stack_i_ref_list))


                # if the registration takes longer than the exposure period, kill it
                # 3 seconds is the assumed time it normally takes to process an image
                signal.alarm(int(self.config['EXPOSURE_PERIOD'] - 3))

                try:
                    stack_data_list = self._stacker.register(stack_i_ref_list, i_ref.binning, self.max_bit_depth)
                except TimeOutException:
                    # stack unaligned images
                    logger.error('Registration exceeded the exposure period, cancel alignment')
                    stack_data_list = [x.opencv_data for x in stack_i_ref_list]

                signal.alarm(0)
            else:
                logger.warning('Bypassing image registration due to low exposure')
                # stack unaligned images
                stack_data_list = [x.opencv_data for x in stack_i_ref_list]
        else:
            # no registration
            stack_data_list = [x.opencv_data for x in stack_i_ref_list]


        stack_start = time.time()


        try:
            stacker_method = getattr(self._stacker, self.stack_method)
            self.image = stacker_method(stack_data_list, numpy_type)
        except AttributeError:
            logger.error('Unknown stacking method: %s', self.stack_method)
            self.image = i_ref.opencv_data
            return


        if self.config.get('IMAGE_STACK_SPLIT'):
            self.image = self.splitscreen(i_ref.opencv_data, self.image)


        stack_elapsed_s = time.time() - stack_start
        logger.info('Stacked %d images (%s) in %0.4f s', len(stack_data_list), self.stack_method, stack_elapsed_s)


    #def subtract_black_level(self, libcamera_black_level):
    #    # not used
    #    i_ref = self.getLatestImage()

    #    if i_ref['calibrated']:
    #        # do not subtract black level if dark frame calibrated
    #        return

    #    # for some reason the black levels are in a 16bit space even though the cameras only return 12 bit data
    #    black_level_depth = int(libcamera_black_level) >> (16 - self.max_bit_depth)

    #    self.image -= (black_level_depth - 10)  # offset slightly


    #def apply_awb_gains(self, libcamera_awb_gains):
    #    # not used
    #    dtype = self.image.dtype

    #    self.image[:, :, 2] = self.image[:, :, 2].astype(numpy.float32) * float(libcamera_awb_gains[0])  # red
    #    self.image[:, :, 0] = self.image[:, :, 0].astype(numpy.float32) * float(libcamera_awb_gains[1])  # blue

    #    self.image = self.image.astype(dtype)


    def apply_color_correction_matrix(self, libcamera_ccm):
        #ccm_start = time.time()


        max_value = (2 ** self.max_bit_depth) - 1

        ### Method 1
        # do not convert to uint16 yet
        ccm_image = numpy.matmul(self.image, numpy.array(libcamera_ccm).T)
        ###


        ### Method 2
        #reshaped_image = self.image.reshape((-1, 3))
        #ccm_image = numpy.matmul(reshaped_image, numpy.array(libcamera_ccm).T)
        #ccm_image = ccm_image.reshape(self.image.shape)
        ###


        ### Method 3
        #ccm_image = numpy.einsum('ijk, mk -> ijm', self.image, libcamera_ccm)
        ###


        self.image = numpy.clip(ccm_image, 0, max_value).astype(self.image.dtype)


        #ccm_elapsed_s = time.time() - ccm_start
        #logger.info('CCM in %0.4f s', ccm_elapsed_s)


    def convert_16bit_to_8bit(self):
        i_ref = self.getLatestImage()

        self.image = self._convert_16bit_to_8bit(i_ref)


    def _convert_16bit_to_8bit(self, i_ref):
        if i_ref.image_bitpix == 8:
            return self.image

        #logger.info('Resampling image from %d to 8 bits', image_bitpix)

        # shifting is 5x faster than division
        shift_factor = self.max_bit_depth - 8

        return numpy.right_shift(self.image, shift_factor).astype(numpy.uint8)


    def rotate_90(self):
        if not self.config.get('IMAGE_ROTATE'):
            return


        try:
            rotate_enum = getattr(cv2, self.config['IMAGE_ROTATE'])
        except AttributeError:
            logger.error('Unknown rotation option: %s', self.config['IMAGE_ROTATE'])
            return


        self._rotate_90(rotate_enum)
        return True


    def _rotate_90(self, rotate_enum):
        self.image = cv2.rotate(self.image, rotate_enum)


    def rotate_angle(self):
        angle = self.config.get('IMAGE_ROTATE_ANGLE')
        keep_size = self.config.get('IMAGE_ROTATE_KEEP_SIZE')
        #use_offset = self.config.get('IMAGE_ROTATE_WITH_OFFSET')

        if not angle:
            return


        self._rotate_angle(angle, keep_size=keep_size, use_offset=False)
        return True


    def _rotate_angle(self, angle, keep_size=False, use_offset=False):
        #rotate_start = time.time()

        height, width = self.image.shape[:2]
        center_x = int(width / 2)
        center_y = int(height / 2)


        # not sure what to do here (or if its in the right place)
        if use_offset:
            #x_offset = self.config.get('LENS_OFFSET_X', 0)
            #y_offset = self.config.get('LENS_OFFSET_Y', 0)
            pass
        else:
            pass


        # consider rotating at center offset
        rot = cv2.getRotationMatrix2D((center_x, center_y), int(angle), 1.0)


        if keep_size:
            bound_w = width
            bound_h = height
        else:
            # rotating will change the size of the resulting image
            abs_cos = abs(rot[0, 0])
            abs_sin = abs(rot[0, 1])

            bound_w = int(height * abs_sin + width * abs_cos)
            bound_h = int(height * abs_cos + width * abs_sin)


        rot[0, 2] += (bound_w / 2) - center_x
        rot[1, 2] += (bound_h / 2) - center_y


        self.image = cv2.warpAffine(self.image, rot, (bound_w, bound_h))

        rot_height, rot_width = self.image.shape[:2]
        mod_height = rot_height % 2
        mod_width = rot_width % 2

        if mod_height or mod_width:
            # width and height need to be divisible by 2 for timelapse
            crop_height = rot_height - mod_height
            crop_width = rot_width - mod_width

            self.image = self.image[
                0:crop_height,
                0:crop_width,
            ]


        #processing_elapsed_s = time.time() - rotate_start
        #logger.warning('Rotation in %0.4f s', processing_elapsed_s)


    def _flip(self, data, cv2_axis):
        return cv2.flip(data, cv2_axis)


    def flip_v(self):
        if not self.config.get('IMAGE_FLIP_V'):
            return

        self.image = self._flip(self.image, 0)
        return True


    def flip_h(self):
        if not self.config.get('IMAGE_FLIP_H'):
            return

        self.image = self._flip(self.image, 1)
        return True


    def detectLines(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        i_ref = self.getLatestImage()

        i_ref.lines = self._detectLines(i_ref)


    def _detectLines(self, i_ref):
        return self._lineDetect.detectLines(self.image, i_ref.binning)


    def detectStars(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        i_ref = self.getLatestImage()
        i_ref.stars = self._detectStars(i_ref)


    def _detectStars(self, i_ref):
        return self._stars_detect.detectObjects(self.image, i_ref.binning)


    def drawDetections(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        i_ref = self.getLatestImage()

        self.image = self._drawDetections(i_ref)


    def _drawDetections(self, i_ref):
        return self._draw.main(self.image, i_ref.binning)


    def crop_image(self):
        i_ref = self.getLatestImage()

        self.image = self._crop_image(i_ref)


    def _crop_image(self, i_ref):
        if self.config.get('IMAGE_CROP_IMAGE_CIRCLE'):
            image_height, image_width = self.image.shape[:2]

            lens_offset_x = self.config.get('LENS_OFFSET_X', 0)
            lens_offset_y = self.config.get('LENS_OFFSET_Y', 0)
            image_center_x = int(image_width / 2)
            image_center_y = int(image_height / 2)
            radius = int(self.config.get('LENS_IMAGE_CIRCLE', 3000) / 2)

            logger.info('Cropping to image circle (%d px)', radius * 2)


            # need to maintain same offset of image circle
            # offsets have to be doubled since they are added to the radius
            if lens_offset_x >= 0:
                x1 = max(0, (image_center_x - radius))
                x2 = min(image_width, (image_center_x + radius) + (lens_offset_x * 2))
            else:
                x1 = max(0, (image_center_x - radius) + (lens_offset_x * 2))  # offset is negative
                x2 = min(image_width, (image_center_x + radius))

            if lens_offset_y >= 0:
                y1 = max(0, (image_center_y - radius) - (lens_offset_y * 2))
                y2 = min(image_height, (image_center_y + radius))
            else:
                y1 = max(0, (image_center_y - radius))
                y2 = min(image_height, (image_center_y + radius) - (lens_offset_y * 2))  # offset is negative

            cropped_image = self.image[
                y1:y2,
                x1:x2,
            ]


            new_height, new_width = cropped_image.shape[:2]
            logger.info('New cropped size: %d x %d', new_width, new_height)

            return cropped_image


        elif self.config.get('IMAGE_CROP_ROI'):
            # divide the coordinates by binning value
            x1 = int(self.config['IMAGE_CROP_ROI'][0] / i_ref.binning)
            y1 = int(self.config['IMAGE_CROP_ROI'][1] / i_ref.binning)
            x2 = int(self.config['IMAGE_CROP_ROI'][2] / i_ref.binning)
            y2 = int(self.config['IMAGE_CROP_ROI'][3] / i_ref.binning)


            cropped_image = self.image[
                y1:y2,
                x1:x2,
            ]

            new_height, new_width = cropped_image.shape[:2]
            logger.info('New cropped size: %d x %d', new_width, new_height)

            return cropped_image


        return self.image


    def denoise(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            algo = self.config.get('IMAGE_DENOISE')
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                algo = self.config.get('IMAGE_DENOISE')
            else:
                # day
                algo = self.config.get('IMAGE_DENOISE_DAY')


        if not algo:
            return


        try:
            denoise_function = getattr(self._ia_denoise, algo)
        except AttributeError:
            logger.error('Unknown denoise algorithm: %s', algo)
            return


        self.image = self._denoise(denoise_function)


    def _denoise(self, denoise_function):
        return denoise_function(self.image)


    def scnr(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            algo = self.config.get('SCNR_ALGORITHM')
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                algo = self.config.get('SCNR_ALGORITHM')
            else:
                # day
                algo = self.config.get('SCNR_ALGORITHM_DAY')


        if not algo:
            return


        self._scnr(algo)
        return True


    def _scnr(self, algo):

        try:
            scnr_function = getattr(self._ia_scnr, algo)
            self.image = scnr_function(self.image)
        except AttributeError:
            logger.error('Unknown SCNR algorithm: %s', algo)


    def white_balance_manual_bgr(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if len(self.image.shape) == 2:
            # mono
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            WBB_FACTOR = float(self.config.get('WBB_FACTOR', 1.0))
            WBG_FACTOR = float(self.config.get('WBG_FACTOR', 1.0))
            WBR_FACTOR = float(self.config.get('WBR_FACTOR', 1.0))
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                WBB_FACTOR = float(self.config.get('WBB_FACTOR', 1.0))
                WBG_FACTOR = float(self.config.get('WBG_FACTOR', 1.0))
                WBR_FACTOR = float(self.config.get('WBR_FACTOR', 1.0))
            else:
                # day
                WBB_FACTOR = float(self.config.get('WBB_FACTOR_DAY', 1.0))
                WBG_FACTOR = float(self.config.get('WBG_FACTOR_DAY', 1.0))
                WBR_FACTOR = float(self.config.get('WBR_FACTOR_DAY', 1.0))


        if WBB_FACTOR == 1.0 and WBG_FACTOR == 1.0 and WBR_FACTOR == 1.0:
            # no action
            return


        self._white_balance_manual_bgr(WBB_FACTOR, WBG_FACTOR, WBR_FACTOR)
        return True


    def _white_balance_manual_bgr(self, WBB_FACTOR, WBG_FACTOR, WBR_FACTOR):
        b, g, r = cv2.split(self.image)

        #logger.info('Applying manual color balance settings')
        if WBB_FACTOR == 1.0:
            wbb = b
        else:
            wbb = cv2.multiply(b, WBB_FACTOR)

        if WBG_FACTOR == 1.0:
            wbg = g
        else:
            wbg = cv2.multiply(g, WBG_FACTOR)

        if WBR_FACTOR == 1.0:
            wbr = r
        else:
            wbr = cv2.multiply(r, WBR_FACTOR)


        self.image = cv2.merge([wbb, wbg, wbr])


    #def white_balance_bgr_2(self):
    #    if len(self.image.shape) == 2:
    #        # mono
    #        return

    #    lab = cv2.cvtColor(self.image, cv2.COLOR_BGR2LAB)
    #    avg_a = numpy.average(lab[:, :, 1])
    #    avg_b = numpy.average(lab[:, :, 2])
    #    lab[:, :, 1] = lab[:, :, 1] - ((avg_a - 128) * (lab[:, :, 0] / 255.0) * 1.1)
    #    lab[:, :, 2] = lab[:, :, 2] - ((avg_b - 128) * (lab[:, :, 0] / 255.0) * 1.1)
    #    self.image = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


    #def median_blur(self):
    #    if self.focus_mode:
    #        # disable processing in focus mode
    #        return

    #    data_blur = cv2.medianBlur(self.image, ksize=3)
    #    self.image = data_blur


    #def fastDenoise(self):
    #    if self.focus_mode:
    #        # disable processing in focus mode
    #        return

    #    data_denoise = cv2.fastNlMeansDenoisingColored(
    #        self.image,
    #        None,
    #        h=3,
    #        hColor=3,
    #        templateWindowSize=7,
    #        searchWindowSize=21,
    #    )

    #    self.image = data_denoise


    def white_balance_auto_bgr(self):
        if self.focus_mode:
            # disable processing in focus mode
            return

        if len(self.image.shape) == 2:
            # mono
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            auto_wb = self.config.get('AUTO_WB')
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                auto_wb = self.config.get('AUTO_WB')
            else:
                # day
                auto_wb = self.config.get('AUTO_WB_DAY')


        if not auto_wb:
            return


        self._white_balance_auto_bgr()
        return True


    def _white_balance_auto_bgr(self):
        ### This seems to work
        b, g, r = cv2.split(self.image)
        b_avg = cv2.mean(b)[0]
        g_avg = cv2.mean(g)[0]
        r_avg = cv2.mean(r)[0]

        # Find the gain of each channel
        k = (b_avg + g_avg + r_avg) / 3

        try:
            kb = k / b_avg
        except ZeroDivisionError:
            kb = k / 0.1

        try:
            kg = k / g_avg
        except ZeroDivisionError:
            kg = k / 0.1

        try:
            kr = k / r_avg
        except ZeroDivisionError:
            kr = k / 0.1

        b = cv2.multiply(b, kb)
        g = cv2.multiply(g, kg)
        r = cv2.multiply(r, kr)

        self.image = cv2.merge([b, g, r])


    def white_balance_mtf(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if len(self.image.shape) == 2:
            # mono
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            WBB_MTF_MIDTONES = float(self.config.get('WBB_MTF_MIDTONES', 0.5))
            WBG_MTF_MIDTONES = float(self.config.get('WBG_MTF_MIDTONES', 0.5))
            WBR_MTF_MIDTONES = float(self.config.get('WBR_MTF_MIDTONES', 0.5))
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                WBB_MTF_MIDTONES = float(self.config.get('WBB_MTF_MIDTONES', 0.5))
                WBG_MTF_MIDTONES = float(self.config.get('WBG_MTF_MIDTONES', 0.5))
                WBR_MTF_MIDTONES = float(self.config.get('WBR_MTF_MIDTONES', 0.5))
            else:
                # day
                WBB_MTF_MIDTONES = float(self.config.get('WBB_MTF_MIDTONES_DAY', 0.5))
                WBG_MTF_MIDTONES = float(self.config.get('WBG_MTF_MIDTONES_DAY', 0.5))
                WBR_MTF_MIDTONES = float(self.config.get('WBR_MTF_MIDTONES_DAY', 0.5))


        if WBB_MTF_MIDTONES == 0.5 and WBG_MTF_MIDTONES == 0.5 and WBR_MTF_MIDTONES == 0.5:
            # no action
            return


        self._white_balance_mtf(WBB_MTF_MIDTONES, WBG_MTF_MIDTONES, WBR_MTF_MIDTONES)
        return True


    def _white_balance_mtf(self, WBB_MTF_MIDTONES, WBG_MTF_MIDTONES, WBR_MTF_MIDTONES):
        if self._wb_mtf_night != self.night_av[constants.NIGHT_NIGHT]:
            self._wb_mtf_night = self.night_av[constants.NIGHT_NIGHT]
            self._wbb_mtf_lut = None  # recalculate LUT
            self._wbg_mtf_lut = None  # recalculate LUT
            self._wbr_mtf_lut = None  # recalculate LUT


        if isinstance(self._wbb_mtf_lut, type(None)):
            self._wbb_mtf_lut = self._generate_white_balance_lut(WBB_MTF_MIDTONES)

        if isinstance(self._wbg_mtf_lut, type(None)):
            self._wbg_mtf_lut = self._generate_white_balance_lut(WBG_MTF_MIDTONES)

        if isinstance(self._wbr_mtf_lut, type(None)):
            self._wbr_mtf_lut = self._generate_white_balance_lut(WBR_MTF_MIDTONES)


        b, g, r = cv2.split(self.image)


        mtf_b = self._wbb_mtf_lut.take(b, mode='raise')
        mtf_g = self._wbg_mtf_lut.take(g, mode='raise')
        mtf_r = self._wbr_mtf_lut.take(r, mode='raise')


        self.image = cv2.merge((mtf_b, mtf_g, mtf_r))


    def _generate_white_balance_lut(self, midtones):
        shadows_val = 0  # no clipping
        highlights_val = 255

        data_max = 255

        range_array = numpy.arange(0, data_max + 1, dtype=numpy.float32)

        # these will result in 1.0 normalized values
        lut = (range_array - shadows_val) / (highlights_val - shadows_val)
        lut = ((midtones - 1) * lut) / (((2 * midtones - 1) * lut) - midtones)

        # back to real values
        lut = lut * data_max


        lut[lut < 0] = 0  # clip low end
        lut[lut > data_max] = data_max  # clip high end

        lut = lut.astype(numpy.uint8)  # this must come after clipping

        #logger.info('Min: %d, Max: %d', numpy.min(lut), numpy.max(lut))

        return lut


    def saturation_adjust(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if len(self.image.shape) == 2:
            # mono
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            SATURATION_FACTOR = float(self.config.get('SATURATION_FACTOR', 1.0))
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                SATURATION_FACTOR = float(self.config.get('SATURATION_FACTOR', 1.0))
            else:
                # day
                SATURATION_FACTOR = float(self.config.get('SATURATION_FACTOR_DAY', 1.0))


        if SATURATION_FACTOR == 1.0:
            # no action
            return


        self._saturation_adjust(SATURATION_FACTOR)
        return True


    def _saturation_adjust(self, SATURATION_FACTOR):
        image_hsv = cv2.cvtColor(self.image, cv2.COLOR_BGR2HSV)

        sat = image_hsv[:, :, 1]

        #logger.info('Applying saturation settings')
        image_hsv[:, :, 1] = cv2.multiply(sat, SATURATION_FACTOR)

        self.image = cv2.cvtColor(image_hsv, cv2.COLOR_HSV2BGR)


    def contrast_clahe(self):
        if self.focus_mode:
            # disable processing in focus mode
            return

        #logger.info('Performing CLAHE contrast enhance')

        clip_limit = self.config.get('CLAHE_CLIPLIMIT', 3.0)
        grid_size = self.config.get('CLAHE_GRIDSIZE', 8)

        ### ohhhh, contrasty
        clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(grid_size, grid_size))

        if len(self.image.shape) == 2:
            # mono
            self.image = clahe.apply(self.image)
            return

        # color, apply to luminance
        lab = cv2.cvtColor(self.image, cv2.COLOR_BGR2LAB)

        lum = lab[:, :, 0]

        lab[:, :, 0] = clahe.apply(lum)

        self.image = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


    def contrast_clahe_16bit(self):
        if self.focus_mode:
            # disable processing in focus mode
            return

        #logger.info('Performing 16-bit CLAHE contrast enhance')

        clip_limit = self.config.get('CLAHE_CLIPLIMIT', 3.0)
        grid_size = self.config.get('CLAHE_GRIDSIZE', 8)


        ### ohhhh, contrasty
        clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(grid_size, grid_size))


        if len(self.image.shape) == 2:
            # mono
            self.image = clahe.apply(self.image)
            return


        if self.max_bit_depth == 8:
            numpy_dtype = numpy.uint8
        else:
            numpy_dtype = numpy.uint16


        max_value = (2 ** self.max_bit_depth) - 1

        # float32 normalized values
        norm_image = (self.image / max_value).astype(numpy.float32)


        # color, apply to luminance
        # cvtColor() only accepts uint8 and normalized float32
        lab = cv2.cvtColor(norm_image, cv2.COLOR_BGR2LAB)

        # clahe only accepts uint8 and uint16
        # luminance is a float between 0-100, which needs to be remapped to a 16bit int
        cl_u16 = clahe.apply((lab[:, :, 0] * 655).astype(numpy_dtype))  # a little less than 65535 / 100

        # map luminance back to 0-100
        lab[:, :, 0] = (cl_u16 / 656).astype(numpy.float32)  # a little more than 655.35

        #logger.info('L min: %0.4f', numpy.min(lab[:, :, 0]))
        #logger.info('L max: %0.4f', numpy.max(lab[:, :, 0]))

        # convert back to uint8 or uint16
        self.image = (cv2.cvtColor(lab, cv2.COLOR_LAB2BGR) * max_value).astype(numpy_dtype)


    def apply_gamma_correction(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            GAMMA_CORRECTION = float(self.config.get('GAMMA_CORRECTION', 1.0))
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                GAMMA_CORRECTION = float(self.config.get('GAMMA_CORRECTION', 1.0))
            else:
                # day
                GAMMA_CORRECTION = float(self.config.get('GAMMA_CORRECTION_DAY', 1.0))


        if GAMMA_CORRECTION == 1.0:
            # no action
            return


        self._apply_gamma_correction(GAMMA_CORRECTION)
        return True


    def _apply_gamma_correction(self, gamma):
        if self._gamma_lut is None or self._gamma_lut_gamma != gamma:
            range_array = numpy.arange(0, 256, dtype=numpy.float32)
            self._gamma_lut = (((range_array / 255) ** (1.0 / gamma)) * 255).astype(numpy.uint8)
            self._gamma_lut_gamma = gamma


        self.image = self._gamma_lut.take(self.image, mode='raise')


    def sharpen(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if self.config.get('USE_NIGHT_COLOR', True):
            SHARPEN_AMOUNT = float(self.config.get('SHARPEN_AMOUNT', 0.0))
        else:
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                SHARPEN_AMOUNT = float(self.config.get('SHARPEN_AMOUNT', 0.0))
            else:
                # day
                SHARPEN_AMOUNT = float(self.config.get('SHARPEN_AMOUNT_DAY', 0.0))


        if SHARPEN_AMOUNT == 0.0:
            # no action
            return


        self.image = self._sharpen(SHARPEN_AMOUNT)

        return True


    def _sharpen(self, amount):
        # Unsharp mask: sharpened = original + amount * (original - blurred)
        # GaussianBlur with small kernel extracts low-frequency component;
        # subtracting it amplifies high-frequency detail (edges/stars).
        blurred_image = cv2.GaussianBlur(self.image, (0, 0), sigmaX=2)
        return cv2.addWeighted(self.image, 1.0 + amount, blurred_image, -amount, 0)


    def colorize(self):
        if len(self.image.shape) == 3:
            # already color
            return

        self.image = cv2.cvtColor(self.image, cv2.COLOR_GRAY2BGR)


    def circleHoles(self, i_ref):
        if len(self.image.shape) == 2:
            color_bgr = 255  # mono
        else:
            color_bgr = (0, 0, 64)

        for y, x in numpy.argwhere(i_ref.hole_mask):
            cv2.circle(
                img=self.image,
                center=(x, y),
                radius=10,
                color=color_bgr,
                thickness=1,
            )


    def apply_image_circle_mask(self, binning):
        if not self.config.get('IMAGE_CIRCLE_MASK', {}).get('ENABLE'):
            return

        if isinstance(self._image_circle_alpha_mask_dict.get(binning), type(None)):
            self._image_circle_alpha_mask_dict[binning] = self._generate_image_circle_mask(self.image, binning)


        #alpha_start = time.time()

        self.image = (self.image * self._image_circle_alpha_mask_dict[binning]).astype(numpy.uint8)


        if self.config.get('IMAGE_CIRCLE_MASK', {}).get('OUTLINE'):
            image_height, image_width = self.image.shape[:2]

            center_x = int(image_width / 2) + int(self.config.get('LENS_OFFSET_X', 0) / binning)
            center_y = int(image_height / 2) - int(self.config.get('LENS_OFFSET_Y', 0) / binning)  # minus
            radius = int((self.config['IMAGE_CIRCLE_MASK']['DIAMETER'] / 2) / binning)

            cv2.circle(
                img=self.image,
                center=(center_x, center_y),
                radius=radius,
                color=(64, 64, 64),
                thickness=3,
            )


        #alpha_elapsed_s = time.time() - alpha_start
        #logger.info('Image circle mask in %0.4f s', alpha_elapsed_s)


    def apply_image_composition(self, binning):
        """Apply fixed-position overlays in the production capture order.

        Keep this sequence shared with the image-processing preview. Labels
        and capture charts are rendered separately because they require
        capture-time hook data and database-backed history.
        """
        self.apply_logo_overlay(binning)
        self.scale_image()
        self.add_border()
        self.moon_overlay()
        self.chart_bounds = self.lightgraph_overlay()
        if not self.focus_mode:
            self._country_flag_overlay.apply(self.image, self.max_bit_depth)
        self.image_overlay()
        self.orb_image()
        self.cardinal_dirs_label()


    def apply_logo_overlay(self, binning):
        """Composite the cached visible logo crop and record its image-space bounds."""
        logo_overlay = self.config.get('LOGO_OVERLAY', '')
        self.logo_overlay_bounds = None
        if not logo_overlay:
            return

        if isinstance(self._overlay_dict.get(binning), bool):
            logger.error('Logo overlay failed to load')
            return

        if self._overlay_dict.get(binning) is None:
            self._overlay_dict[binning], self._alpha_mask_dict[binning] = self._load_logo_overlay(self.image, binning)
            if isinstance(self._overlay_dict.get(binning), bool):
                logger.error('Logo overlay failed to load')
                return

        overlay = self._overlay_dict.get(binning)
        alpha_mask = self._alpha_mask_dict.get(binning)
        if overlay is None or alpha_mask is None:
            return

        # Trim transparent canvas once per cached logo. This also handles
        # pre-populated cache entries and keeps the original canvas origin.
        if binning not in self._logo_overlay_origin_dict:
            visible_y, visible_x = numpy.nonzero(alpha_mask[:, :, 0] > 0)
            if visible_x.size == 0:
                self._overlay_dict[binning] = overlay[0:0, 0:0]
                self._alpha_mask_dict[binning] = alpha_mask[0:0, 0:0]
                self._logo_overlay_origin_dict[binning] = (0, 0)
                return

            x0, x1 = int(visible_x.min()), int(visible_x.max()) + 1
            y0, y1 = int(visible_y.min()), int(visible_y.max()) + 1
            self._overlay_dict[binning] = overlay[y0:y1, x0:x1]
            self._alpha_mask_dict[binning] = alpha_mask[y0:y1, x0:x1]
            self._logo_overlay_origin_dict[binning] = (x0, y0)

        overlay = self._overlay_dict[binning]
        alpha_mask = self._alpha_mask_dict[binning]
        if overlay.size == 0:
            return

        image_height, image_width = self.image.shape[:2]

        # Offsets use final composition-preview coordinates. The logo is
        # composited before IMAGE_SCALE, so convert them to pre-scale pixels.
        image_scale = 100 if self.focus_mode else self.config.get('IMAGE_SCALE', 100)
        offset_x = int(self.config.get('LOGO_OVERLAY_X', 0) * 100 / image_scale)
        offset_y = int(self.config.get('LOGO_OVERLAY_Y', 0) * 100 / image_scale)

        origin_x, origin_y = self._logo_overlay_origin_dict[binning]
        logo_x = origin_x + offset_x
        logo_y = origin_y + offset_y
        overlay_height, overlay_width = overlay.shape[:2]

        dst_x0 = max(0, logo_x)
        dst_y0 = max(0, logo_y)
        dst_x1 = min(image_width, logo_x + overlay_width)
        dst_y1 = min(image_height, logo_y + overlay_height)
        if dst_x1 <= dst_x0 or dst_y1 <= dst_y0:
            return

        src_x0 = dst_x0 - logo_x
        src_y0 = dst_y0 - logo_y
        src_x1 = src_x0 + dst_x1 - dst_x0
        src_y1 = src_y0 + dst_y1 - dst_y0

        self.logo_overlay_bounds = (dst_x0, dst_y0, dst_x1 - dst_x0, dst_y1 - dst_y0)

        source_overlay = overlay[src_y0:src_y1, src_x0:src_x1]
        source_alpha = alpha_mask[src_y0:src_y1, src_x0:src_x1]
        destination = self.image[dst_y0:dst_y1, dst_x0:dst_x1]
        self.image[dst_y0:dst_y1, dst_x0:dst_x1] = (
            destination * (1 - source_alpha) + source_overlay * source_alpha
        ).astype(numpy.uint8)


    #def equalizeHistogram(self, data):
    #    if self.focus_mode:
    #        # disable processing in focus mode
    #        return

    #    if len(data.shape) == 2:
    #        # mono
    #        return cv2.equalizeHist(data)

    #    # color, apply to luminance
    #    lab = cv2.cvtColor(data, cv2.COLOR_BGR2LAB)

    #    l, a, b = cv2.split(lab)

    #    cl = cv2.equalizeHist(l)

    #    new_lab = cv2.merge((cl, a, b))

    #    return cv2.cvtColor(new_lab, cv2.COLOR_LAB2BGR)


    #def equalizeHistogramColor(self, data):
    #    if self.focus_mode:
    #        # disable processing in focus mode
    #        return

    #    if len(data.shape) == 2:
    #        # mono
    #        return data_bytes

    #    ycrcb_img = cv2.cvtColor(data, cv2.COLOR_BGR2YCrCb)
    #    ycrcb_img[:, :, 0] = cv2.equalizeHist(ycrcb_img[:, :, 0])
    #    return cv2.cvtColor(ycrcb_img, cv2.COLOR_YCrCb2BGR)


    def scale_image(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        scale = self.config.get('IMAGE_SCALE', 100)

        if scale == 100:
            return


        self._scale_image(scale)
        return True


    def _scale_image(self, scale):
        image_height, image_width = self.image.shape[:2]

        new_height = int(image_height * scale / 100.0)
        new_width = int(image_width * scale / 100.0)

        # ensure size is divisible by 2
        new_height = new_height - (new_height % 2)
        new_width = new_width - (new_width % 2)

        logger.info('Scaling image by %d%%, new size: %d x %d', scale, new_width, new_height)

        self.image = cv2.resize(self.image, (new_width, new_height), interpolation=cv2.INTER_AREA)

        if self.logo_overlay_bounds:
            x, y, width, height = self.logo_overlay_bounds
            scale_x = new_width / image_width
            scale_y = new_height / image_height
            left = max(0, int(numpy.floor(x * scale_x)))
            top = max(0, int(numpy.floor(y * scale_y)))
            right = min(new_width, int(numpy.ceil((x + width) * scale_x)))
            bottom = min(new_height, int(numpy.ceil((y + height) * scale_y)))
            self.logo_overlay_bounds = (
                left,
                top,
                max(0, right - left),
                max(0, bottom - top),
            ) if right > left and bottom > top else None


    def splitscreen(self, original_data, new_data):
        # if flip horizontal is set, this data will swap sides later
        if self.config.get('IMAGE_FLIP_H'):
            left_data = new_data
            right_data = original_data
        else:
            left_data = original_data
            right_data = new_data


        image_height, image_width = left_data.shape[:2]

        half_width = int(image_width / 2)

        # left side
        left_mask = numpy.zeros((image_height, image_width), dtype=numpy.uint8)
        cv2.rectangle(
            img=left_mask,
            pt1=(0, 0),
            #pt2=(half_width, image_height),
            pt2=(half_width - 1, image_height),  # ensure a black line is down the center
            color=255,
            thickness=cv2.FILLED,
        )

        masked_left = cv2.bitwise_and(left_data, left_data, mask=left_mask)

        # right side
        right_mask = numpy.zeros((image_height, image_width), dtype=numpy.uint8)
        cv2.rectangle(
            img=right_mask,
            pt1=(half_width + 1, 0),
            pt2=(image_width, image_height),
            color=255,
            thickness=cv2.FILLED,
        )

        masked_right = cv2.bitwise_and(right_data, right_data, mask=right_mask)

        return numpy.maximum(masked_left, masked_right)


    def update_astrometric_data(self, now):
        utcnow = now.astimezone(timezone.utc)  # ephem expects UTC dates
        #utcnow = now.astimezone(timezone.utc) - timedelta(hours=13)  # testing

        obs = ephem.Observer()
        obs.lon = math.radians(self.position_av[constants.POSITION_LONGITUDE])
        obs.lat = math.radians(self.position_av[constants.POSITION_LATITUDE])
        obs.elevation = self.position_av[constants.POSITION_ELEVATION]


        # disable atmospheric refraction calcs
        obs.pressure = 0


        obs.date = utcnow

        self.astrometric_data['sidereal_time'] = str(obs.sidereal_time())


        sun = ephem.Sun()
        sun.compute(obs)
        sun_alt = math.degrees(sun.alt)
        self.astrometric_data['sun_alt'] = sun_alt

        if sun_alt >= 0:
            self.astrometric_data['sun_up'] = 'Yes'
        else:
            self.astrometric_data['sun_up'] = 'No'


        moon = ephem.Moon()
        moon.compute(obs)
        moon_alt = math.degrees(moon.alt)
        self.astrometric_data['moon_alt'] = moon_alt
        self.astrometric_data['moon_phase'] = moon.moon_phase * 100.0

        sun_lon = ephem.Ecliptic(sun).lon
        moon_lon = ephem.Ecliptic(moon).lon
        sm_angle = (moon_lon - sun_lon) % math.tau
        self.astrometric_data['moon_cycle'] = (sm_angle / math.tau) * 100

        if moon_alt >= 0:
            self.astrometric_data['moon_up'] = 'Yes'
        else:
            self.astrometric_data['moon_up'] = 'No'


        obs.date = utcnow  # reset
        sun.compute(obs)

        try:
            sun_next_rise = obs.next_rising(sun)
            self.astrometric_data['sun_next_rise'] = ephem.localtime(sun_next_rise).strftime('%H:%M')
            self.astrometric_data['sun_next_rise_h'] = (sun_next_rise.datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
        except ephem.NeverUpError:
            self.astrometric_data['sun_next_rise'] = '--:--'
            self.astrometric_data['sun_next_rise_h'] = 0.0
        except ephem.AlwaysUpError:
            self.astrometric_data['sun_next_rise'] = '--:--'
            self.astrometric_data['sun_next_rise_h'] = 0.0


        obs.date = utcnow  # reset
        sun.compute(obs)

        try:
            sun_next_set = obs.next_setting(sun)
            self.astrometric_data['sun_next_set'] = ephem.localtime(sun_next_set).strftime('%H:%M')
            self.astrometric_data['sun_next_set_h'] = (sun_next_set.datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
        except ephem.NeverUpError:
            self.astrometric_data['sun_next_set'] = '--:--'
            self.astrometric_data['sun_next_set_h'] = 0.0
        except ephem.AlwaysUpError:
            self.astrometric_data['sun_next_set'] = '--:--'
            self.astrometric_data['sun_next_set_h'] = 0.0


        obs.horizon = math.radians(-18.0)
        obs.date = utcnow  # reset
        sun.compute(obs)

        try:
            sun_next_astro_twilight_rise = obs.next_rising(sun)
            self.astrometric_data['sun_next_astro_twilight_rise'] = ephem.localtime(sun_next_astro_twilight_rise).strftime('%H:%M')
            self.astrometric_data['sun_next_astro_twilight_rise_h'] = (sun_next_astro_twilight_rise.datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
        except ephem.NeverUpError:
            self.astrometric_data['sun_next_astro_twilight_rise'] = '--:--'
            self.astrometric_data['sun_next_astro_twilight_rise_h'] = 0.0
        except ephem.AlwaysUpError:
            self.astrometric_data['sun_next_astro_twilight_rise'] = '--:--'
            self.astrometric_data['sun_next_astro_twilight_rise_h'] = 0.0


        obs.date = utcnow  # reset
        sun.compute(obs)

        try:
            sun_next_astro_twilight_set = obs.next_setting(sun)
            self.astrometric_data['sun_next_astro_twilight_set'] = ephem.localtime(sun_next_astro_twilight_set).strftime('%H:%M')
            self.astrometric_data['sun_next_astro_twilight_set_h'] = (sun_next_astro_twilight_set.datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
        except ephem.NeverUpError:
            self.astrometric_data['sun_next_astro_twilight_set'] = '--:--'
            self.astrometric_data['sun_next_astro_twilight_set_h'] = 0.0
        except ephem.AlwaysUpError:
            self.astrometric_data['sun_next_astro_twilight_set'] = '--:--'
            self.astrometric_data['sun_next_astro_twilight_set_h'] = 0.0


        obs.horizon = math.radians(0.0)  # reset horizon
        obs.date = utcnow  # reset
        moon.compute(obs)

        try:
            moon_next_rise = obs.next_rising(moon)
            self.astrometric_data['moon_next_rise'] = ephem.localtime(moon_next_rise).strftime('%H:%M')
            self.astrometric_data['moon_next_rise_h'] = (moon_next_rise.datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
        except ephem.NeverUpError:
            self.astrometric_data['moon_next_rise'] = '--:--'
            self.astrometric_data['moon_next_rise_h'] = 0.0
        except ephem.AlwaysUpError:
            self.astrometric_data['moon_next_rise'] = '--:--'
            self.astrometric_data['moon_next_rise_h'] = 0.0


        obs.date = utcnow  # reset
        moon.compute(obs)

        try:
            moon_next_set = obs.next_setting(moon)
            self.astrometric_data['moon_next_set'] = ephem.localtime(moon_next_set).strftime('%H:%M')
            self.astrometric_data['moon_next_set_h'] = (moon_next_set.datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
        except ephem.NeverUpError:
            self.astrometric_data['moon_next_set'] = '--:--'
            self.astrometric_data['moon_next_set_h'] = 0.0
        except ephem.AlwaysUpError:
            self.astrometric_data['moon_next_set'] = '--:--'
            self.astrometric_data['moon_next_set_h'] = 0.0


        obs.date = utcnow  # reset

        mercury = ephem.Mercury()
        mercury.compute(obs)
        mercury_alt = math.degrees(mercury.alt)
        self.astrometric_data['mercury_alt'] = mercury_alt

        if mercury_alt >= 0:
            self.astrometric_data['mercury_up'] = 'Yes'
        else:
            self.astrometric_data['mercury_up'] = 'No'


        venus = ephem.Venus()
        venus.compute(obs)
        venus_alt = math.degrees(venus.alt)
        self.astrometric_data['venus_alt'] = venus_alt
        self.astrometric_data['venus_phase'] = venus.phase

        if venus_alt >= 0:
            self.astrometric_data['venus_up'] = 'Yes'
        else:
            self.astrometric_data['venus_up'] = 'No'


        mars = ephem.Mars()
        mars.compute(obs)
        mars_alt = math.degrees(mars.alt)
        self.astrometric_data['mars_alt'] = mars_alt

        if mars_alt >= 0:
            self.astrometric_data['mars_up'] = 'Yes'
        else:
            self.astrometric_data['mars_up'] = 'No'


        jupiter = ephem.Jupiter()
        jupiter.compute(obs)
        jupiter_alt = math.degrees(jupiter.alt)
        self.astrometric_data['jupiter_alt'] = jupiter_alt

        if jupiter_alt >= 0:
            self.astrometric_data['jupiter_up'] = 'Yes'
        else:
            self.astrometric_data['jupiter_up'] = 'No'

        saturn = ephem.Saturn()
        saturn.compute(obs)
        saturn_alt = math.degrees(saturn.alt)
        self.astrometric_data['saturn_alt'] = saturn_alt

        if saturn_alt >= 0:
            self.astrometric_data['saturn_up'] = 'Yes'
        else:
            self.astrometric_data['saturn_up'] = 'No'


        # separation of 1-3 degrees means a possible eclipse
        self.astrometric_data['sun_moon_sep'] = abs((ephem.separation(moon, sun) / (math.pi / 180)) - 180)


        # satellites
        satellite_data = self.populateSatelliteData()

        iss = satellite_data.get('iss')
        if iss:
            iss.compute(obs)

            iss_alt = math.degrees(iss.alt)
            self.astrometric_data['iss_alt'] = iss_alt


            if iss_alt >= 0:
                self.astrometric_data['iss_up'] = '{0:0.0f}°'.format(iss_alt)
            else:
                self.astrometric_data['iss_up'] = 'No'


            try:
                # all next_pass() data may be None
                iss_next_pass = obs.next_pass(iss)

                if not isinstance(iss_next_pass[0], type(None)):
                    self.astrometric_data['iss_next_h'] = (iss_next_pass[0].datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
                else:
                    self.astrometric_data['iss_next_h'] = 0.0

                if not isinstance(iss_next_pass[3], type(None)):
                    self.astrometric_data['iss_next_alt'] = math.degrees(iss_next_pass[3])
                else:
                    self.astrometric_data['iss_next_alt'] = 0.0
            except ValueError as e:  # noqa: F841
                #logger.warning('ISS next pass error: %s', str(e))
                self.astrometric_data['iss_next_h'] = 0.0
                self.astrometric_data['iss_next_alt'] = 0.0
        else:
            self.astrometric_data['iss_alt'] = 0.0
            self.astrometric_data['iss_up'] = 'No data'
            self.astrometric_data['iss_next_h'] = 0.0
            self.astrometric_data['iss_next_alt'] = 0.0


        hst = satellite_data.get('hst')
        if hst:
            hst.compute(obs)

            hst_alt = math.degrees(hst.alt)
            self.astrometric_data['hst_alt'] = hst_alt


            if hst_alt >= 0:
                self.astrometric_data['hst_up'] = '{0:0.0f}°'.format(hst_alt)
            else:
                self.astrometric_data['hst_up'] = 'No'


            try:
                # all next_pass() data may be None
                hst_next_pass = obs.next_pass(hst)

                if not isinstance(hst_next_pass[0], type(None)):
                    self.astrometric_data['hst_next_h'] = (hst_next_pass[0].datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
                else:
                    self.astrometric_data['hst_next_h'] = 0.0

                if not isinstance(hst_next_pass[3], type(None)):
                    self.astrometric_data['hst_next_alt'] = math.degrees(hst_next_pass[3])
                else:
                    self.astrometric_data['hst_next_h'] = 0.0
            except ValueError as e:  # noqa: F841
                #logger.warning('HST next pass error: %s', str(e))
                self.astrometric_data['hst_next_h'] = 0.0
                self.astrometric_data['hst_next_alt'] = 0.0
        else:
            self.astrometric_data['hst_alt'] = 0.0
            self.astrometric_data['hst_up'] = 'No data'
            self.astrometric_data['hst_next_h'] = 0.0
            self.astrometric_data['hst_next_alt'] = 0.0


        tiangong = satellite_data.get('tiangong')
        if tiangong:
            tiangong.compute(obs)

            tiangong_alt = math.degrees(tiangong.alt)
            self.astrometric_data['tiangong_alt'] = tiangong_alt


            if tiangong_alt >= 0:
                self.astrometric_data['tiangong_up'] = '{0:0.0f}°'.format(tiangong_alt)
            else:
                self.astrometric_data['tiangong_up'] = 'No'


            try:
                # all next_pass() data may be None
                tiangong_next_pass = obs.next_pass(tiangong)

                if not isinstance(tiangong_next_pass[0], type(None)):
                    self.astrometric_data['tiangong_next_h'] = (tiangong_next_pass[0].datetime() - utcnow.replace(tzinfo=None)).total_seconds() / 3600
                else:
                    self.astrometric_data['tiangong_next_h'] = 0.0

                if not isinstance(tiangong_next_pass[3], type(None)):
                    self.astrometric_data['tiangong_next_alt'] = math.degrees(tiangong_next_pass[3])
                else:
                    self.astrometric_data['tiangong_next_alt'] = 0.0
            except ValueError as e:  # noqa: F841
                #logger.warning('TIANGONG next pass error: %s', str(e))
                self.astrometric_data['tiangong_next_h'] = 0.0
                self.astrometric_data['tiangong_next_alt'] = 0.0
        else:
            self.astrometric_data['tiangong_alt'] = 0.0
            self.astrometric_data['tiangong_up'] = 'No data'
            self.astrometric_data['tiangong_next_h'] = 0.0
            self.astrometric_data['tiangong_next_alt'] = 0.0


    def populateSatelliteData(self):
        satellite_data = dict()

        for sat_key, sat_data in self.satellite_dict.items():
            # there may be multiple satellites of the same name, usually pieces of the same rocket
            sat_entry = IndiAllSkyDbTleDataTable.query\
                .filter(IndiAllSkyDbTleDataTable.group == sat_data['group'])\
                .filter(IndiAllSkyDbTleDataTable.title == sat_data['title'])\
                .order_by(IndiAllSkyDbTleDataTable.id.desc())\
                .first()


            if not sat_entry:
                logger.warning('Satellite data not found: %s', sat_data['title'])
                continue

            #logger.info('Found satellite data: %s', sat_name)

            try:
                sat = ephem.readtle(sat_entry.title, sat_entry.line1, sat_entry.line2)
            except ValueError as e:
                logger.error('Satellite TLE data error: %s', str(e))
                continue

            satellite_data[sat_key] = sat

        return satellite_data


    def _filter_disabled_image_label_groups(self, image_label_tmpl):
        """Remove template groups disabled by their stable, zero-based group IDs."""
        disabled_groups_raw = self.config.get('IMAGE_LABEL_GROUPS_DISABLED', '')
        disabled_groups = set()
        if isinstance(disabled_groups_raw, str):
            for group_id in disabled_groups_raw.split(','):
                group_id = group_id.strip()
                if group_id.isdigit():
                    disabled_groups.add(int(group_id))

        if not disabled_groups:
            return image_label_tmpl

        # Templates may encode line breaks as literal \n sequences.
        template_lines = re.split(r'\r?\n|\\n', image_label_tmpl)
        group_starts = [
            index for index, line in enumerate(template_lines)
            if re.match(r'^\s*#\s*xy\s*:', line, re.IGNORECASE)
        ]
        if not group_starts:
            return '' if 0 in disabled_groups else image_label_tmpl

        # Group IDs follow visible template order. Comment-only directives
        # before the first #xy belong to that positioned group.
        preamble_lines = template_lines[:group_starts[0]]
        has_preamble = any(
            line.strip() and not line.lstrip().startswith('#')
            for line in preamble_lines
        )
        if has_preamble:
            group_starts.insert(0, 0)
        else:
            group_starts[0] = 0

        filtered_lines = []
        for group_index, start in enumerate(group_starts):
            end = group_starts[group_index + 1] if group_index + 1 < len(group_starts) else len(template_lines)
            group_lines = template_lines[start:end]
            if group_index not in disabled_groups:
                filtered_lines.extend(group_lines)
            else:
                # Directives draw no text. Retain #xy so later group IDs stay
                # stable, and size/color/anchor because they carry over to the
                # groups that follow.
                filtered_lines.extend(
                    line for line in group_lines
                    if line.lstrip().startswith('#')
                )

        return '\n'.join(filtered_lines)


    def _remove_disabled_celestial_fields(self, image_label_tmpl):
        """Remove disabled Sun, Moon and planet altitude placeholders cleanly."""
        orb_config = self.config.get('ORB_PROPERTIES', {})
        celestial_fields = ('sun', 'moon', 'mercury', 'venus', 'mars', 'jupiter', 'saturn')
        disabled_fields = [
            name + '_alt'
            for name in celestial_fields
            if not orb_config.get(name.upper() + '_ENABLE', True)
        ]
        for field in disabled_fields:
            # The Moon line includes phase before altitude; preserve its phase.
            if field == 'moon_alt' and re.search(
                    r'\{moon_phase(?:![sra])?(?::[^{}]*)?\}[^\n]*\{moon_alt(?:![sra])?(?::[^{}]*)?\}',
                    image_label_tmpl):
                image_label_tmpl = re.sub(
                    r'\s*\{' + re.escape(field) + r'(?:![sra])?(?::[^{}]*)?\}\s*°?',
                    '',
                    image_label_tmpl,
                )
                continue

            # Remove the value, its simple preceding label and degree marker.
            image_label_tmpl = re.sub(
                r'\b[A-Za-z][\w-]*\s+(?=\{' + re.escape(field) + r'(?:![sra])?(?::[^{}]*)?\})'
                r'\{' + re.escape(field) + r'(?:![sra])?(?::[^{}]*)?\}\s*°?',
                '',
                image_label_tmpl,
            )

        return image_label_tmpl

    def _show_location_as_text(self, image_label_tmpl, install_location):
        """Show the install location above the date and coordinates, when enabled."""
        if (
                not install_location
                or not self.config.get('IMAGE_LABEL_LOCATION_TEXT', False)
                or '{install_location' in image_label_tmpl
        ):
            return image_label_tmpl

        lines = re.split(r'\r?\n|\\n', image_label_tmpl)
        text_lines = [i for i, line in enumerate(lines) if line.strip() and not line.startswith('#')]
        if not text_lines:
            return image_label_tmpl

        # Use the group with the coordinates, then the date, then the first text.
        anchor = next((
            i
            for field_pattern in (r'\{(?:latitude|longitude)\b', r'\{(?:timestamp|ts)(?:_utc)?\b')
            for i in text_lines
            if re.search(field_pattern, lines[i])
        ), text_lines[0])
        group_start = max(
            (i for i in range(anchor) if re.match(r'^\s*#\s*xy\s*:', lines[i], re.IGNORECASE)),
            default=0,
        )
        # Insert after the group's directives so the text keeps its color and alignment.
        first_text = next(i for i in text_lines if i >= group_start)
        lines.insert(first_text, '{install_location}')
        return '\n'.join(lines)


    def get_image_label(self, i_ref, adsb_aircraft_list, custom_hook_data):
        # gain is int, gain_f is float
        image_label_tmpl = self.config.get('IMAGE_LABEL_TEMPLATE', '{timestamp:%Y%m%d %H:%M:%S}\nExposure {exposure:0.6f}\nGain {gain_f:0.3f}\nTemp {temp:0.1f}{temp_unit:s}\nStars {stars:d}')

        install_location = get_install_location()
        # Add it before filtering so a hidden group also hides its location.
        image_label_tmpl = self._show_location_as_text(image_label_tmpl, install_location)

        image_label_tmpl = self._filter_disabled_image_label_groups(image_label_tmpl)

        if not self.config.get('SMOKE_ENABLE', True):
            image_label_tmpl = '\n'.join([line for line in image_label_tmpl.splitlines() if '{smoke_rating' not in line])

        image_label_tmpl = self._remove_disabled_celestial_fields(image_label_tmpl)

        if self.config.get('TEMP_DISPLAY') == 'f':
            temp_unit = 'F'
        elif self.config.get('TEMP_DISPLAY') == 'k':
            temp_unit = 'K'
        else:
            temp_unit = 'C'


        # calculate rational exposure ("1 1/4")
        exp_whole = int(i_ref.exposure)
        exp_remain = i_ref.exposure - exp_whole

        exp_remain_frac = Fraction(exp_remain).limit_denominator(max_denominator=31250)

        if exp_whole:
            if exp_remain:
                rational_exp = '{0:d} {1:d}/{2:d}'.format(exp_whole, exp_remain_frac.numerator, exp_remain_frac.denominator)
            else:
                rational_exp = '{0:d}'.format(exp_whole)
        else:
            rational_exp = '{0:d}/{1:d}'.format(exp_remain_frac.numerator, exp_remain_frac.denominator)


        label_data = {
            'timestamp'    : i_ref.exp_date,
            'ts'           : i_ref.exp_date,  # shortcut
            'timestamp_utc': i_ref.exp_date_utc,
            'ts_utc'       : i_ref.exp_date_utc,  # shortcut
            'exposure'     : i_ref.exposure,
            'day_date'     : i_ref.day_date,
            'rational_exp' : rational_exp,
            'gain'         : int(i_ref.gain),  # gain originally int
            'gain_f'       : float(i_ref.gain),
            'temp_unit'    : temp_unit,
            'sqm'          : i_ref.sqm_value,
            'stars'        : len(i_ref.stars),
            'detections'   : str(bool(len(i_ref.lines))),
            'owner'        : i_ref.owner,
            'location'     : i_ref.location,
            'install_location' : install_location,
            'kpindex'      : i_ref.kpindex,
            'ovation_max'  : i_ref.ovation_max,
            'aurora_mag_bt'    : i_ref.aurora_mag_bt,
            'aurora_mag_gsm_bz': i_ref.aurora_mag_gsm_bz,
            'aurora_plasma_density' : i_ref.aurora_plasma_density,
            'aurora_plasma_speed'   : i_ref.aurora_plasma_speed,
            'aurora_plasma_temp'    : i_ref.aurora_plasma_temp,
            'aurora_n_hemi_gw'      : i_ref.aurora_n_hemi_gw,
            'aurora_s_hemi_gw'      : i_ref.aurora_s_hemi_gw,
            'smoke_rating'          : constants.SMOKE_RATING_MAP_STR[i_ref.smoke_rating],
            'camera_sqm_raw_mag'    : self.camera_sqm_raw_mag,
            'sun_alt'      : self.astrometric_data['sun_alt'],
            'sun_up'       : self.astrometric_data['sun_up'],
            'sun_next_rise'     : self.astrometric_data['sun_next_rise'],
            'sun_next_rise_h'   : self.astrometric_data['sun_next_rise_h'],
            'sun_next_set'      : self.astrometric_data['sun_next_set'],
            'sun_next_set_h'    : self.astrometric_data['sun_next_set_h'],
            'sun_next_astro_twilight_rise'   : self.astrometric_data['sun_next_astro_twilight_rise'],
            'sun_next_astro_twilight_rise_h' : self.astrometric_data['sun_next_astro_twilight_rise_h'],
            'sun_next_astro_twilight_set'    : self.astrometric_data['sun_next_astro_twilight_set'],
            'sun_next_astro_twilight_set_h'  : self.astrometric_data['sun_next_astro_twilight_set_h'],
            'moon_alt'     : self.astrometric_data['moon_alt'],
            'moon_phase'   : self.astrometric_data['moon_phase'],
            'moon_cycle'   : self.astrometric_data['moon_cycle'],
            'moon_up'      : self.astrometric_data['moon_up'],
            'moon_next_rise'    : self.astrometric_data['moon_next_rise'],
            'moon_next_rise_h'  : self.astrometric_data['moon_next_rise_h'],
            'moon_next_set'     : self.astrometric_data['moon_next_set'],
            'moon_next_set_h'   : self.astrometric_data['moon_next_set_h'],
            'sun_moon_sep' : self.astrometric_data['sun_moon_sep'],
            'mercury_alt'  : self.astrometric_data['mercury_alt'],
            'mercury_up'   : self.astrometric_data['mercury_up'],
            'venus_alt'    : self.astrometric_data['venus_alt'],
            'venus_phase'  : self.astrometric_data['venus_phase'],
            'venus_up'     : self.astrometric_data['venus_up'],
            'mars_alt'     : self.astrometric_data['mars_alt'],
            'mars_up'      : self.astrometric_data['mars_up'],
            'jupiter_alt'  : self.astrometric_data['jupiter_alt'],
            'jupiter_up'   : self.astrometric_data['jupiter_up'],
            'saturn_alt'   : self.astrometric_data['saturn_alt'],
            'saturn_up'    : self.astrometric_data['saturn_up'],
            'iss_alt'      : self.astrometric_data['iss_alt'],
            'iss_up'       : self.astrometric_data['iss_up'],
            'iss_next_h'   : self.astrometric_data['iss_next_h'],
            'iss_next_alt' : self.astrometric_data['iss_next_alt'],
            'hst_alt'      : self.astrometric_data['hst_alt'],
            'hst_up'       : self.astrometric_data['hst_up'],
            'hst_next_h'   : self.astrometric_data['hst_next_h'],
            'hst_next_alt' : self.astrometric_data['hst_next_alt'],
            'tiangong_alt'      : self.astrometric_data['tiangong_alt'],
            'tiangong_up'       : self.astrometric_data['tiangong_up'],
            'tiangong_next_h'   : self.astrometric_data['tiangong_next_h'],
            'tiangong_next_alt' : self.astrometric_data['tiangong_next_alt'],
            'elevation'    : int(self.position_av[constants.POSITION_ELEVATION]),
            'sidereal_time'        : self.astrometric_data['sidereal_time'],
            'stretch_m1_gamma'     : self.config.get('IMAGE_STRETCH', {}).get('MODE1_GAMMA', 0.0),
            'stretch_m1_stddevs'   : self.config.get('IMAGE_STRETCH', {}).get('MODE1_STDDEVS', 0.0),
        }


        if self.config.get('PRIVACY_MODE'):
            label_data['latitude']  = float(round(self.position_av[constants.POSITION_LATITUDE]))
            label_data['longitude'] = float(round(self.position_av[constants.POSITION_LONGITUDE]))
        else:
            label_data['latitude']  = self.position_av[constants.POSITION_LATITUDE]
            label_data['longitude'] = self.position_av[constants.POSITION_LONGITUDE]


        # stacking data
        if self.night_av[constants.NIGHT_MOONMODE] and not self.config.get('IMAGE_STACK_MOONMODE'):
            label_data['stack_method'] = 'Off'
            label_data['stack_count'] = 0
        elif not self.night_av[constants.NIGHT_NIGHT] and not self.config.get('IMAGE_STACK_DAY'):
            label_data['stack_method'] = 'Off'
            label_data['stack_count'] = 0
        else:
            if self.stack_count > 1:
                label_data['stack_method'] = self.config.get('IMAGE_STACK_METHOD', 'maximum').capitalize()
                label_data['stack_count'] = self.config.get('IMAGE_STACK_COUNT', 1)
            else:
                label_data['stack_method'] = 'Off'
                label_data['stack_count'] = 0


        # stretching data
        if self.config.get('IMAGE_STRETCH', {}).get('CLASSNAME'):
            if self.night_av[constants.NIGHT_NIGHT]:
                # night
                label_data['stretch'] = 'On'

                if self.night_av[constants.NIGHT_MOONMODE] and not self.config.get('IMAGE_STRETCH', {}).get('MOONMODE'):
                    label_data['stretch'] = 'Off'
            else:
                # daytime
                if self.config.get('IMAGE_STRETCH', {}).get('DAYTIME'):
                    label_data['stretch'] = 'On'
                else:
                    label_data['stretch'] = 'Off'
        else:
            label_data['stretch'] = 'Off'


        # system temps
        for i in range(60):
            temp_c = self.sensors_temp_av[i]
            temp_f = (temp_c * 9.0 / 5.0) + 32
            temp_k = temp_c + 273.15

            if self.config.get('TEMP_DISPLAY') == 'f':
                sensor_temp = temp_f
            elif self.config.get('TEMP_DISPLAY') == 'k':
                sensor_temp = temp_k
            else:
                sensor_temp = temp_c

            label_data['sensor_temp_{0:d}'.format(i)] = sensor_temp
            label_data['sensor_temp_{0:d}_f'.format(i)] = temp_f
            label_data['sensor_temp_{0:d}_c'.format(i)] = temp_c
            label_data['sensor_temp_{0:d}_k'.format(i)] = temp_k


        # 0 == ccd_temp
        label_data['temp'] = label_data['sensor_temp_0']


        # user sensors
        for i in range(60):
            val = self.sensors_user_av[i]
            label_data['sensor_user_{0:d}'.format(i)] = '' if math.isnan(val) else val

        for i in range(100, 110):
            val = self.sensors_user_av[i]
            label_data['sensor_user_{0:d}'.format(i)] = '' if math.isnan(val) else val


        # rain sensor state - scan TEMP_SENSOR A-F slots for FC-37 classname
        rain_int = round(self.sensors_user_av[constants.SENSOR_USER_RAIN])

        try:
            rain_sensor_status = constants.RAIN_MAP_STR[rain_int]
        except KeyError:
            logger.error('Rain value lookup error')
            rain_sensor_status = 'Error'

        label_data['rain_status'] = rain_sensor_status
        label_data['rain_rate'] = self.sensors_user_av[constants.SENSOR_USER_RAIN_RATE]
        label_data['rain_24h'] = self.sensors_user_av[constants.SENSOR_USER_RAIN_24H]

        label_data['wind_speed'] = self.sensors_user_av[constants.SENSOR_USER_WIND_SPEED]


        # dew heater
        if self.sensors_user_av[constants.SENSOR_USER_DEW_HEATER_LEVEL]:
            label_data['dew_heater_status'] = 'On'
        else:
            label_data['dew_heater_status'] = 'Off'

        # fan
        if self.sensors_user_av[constants.SENSOR_USER_FAN_LEVEL]:
            label_data['fan_status'] = 'On'
        else:
            label_data['fan_status'] = 'Off'


        # wind direction
        try:
            label_data['wind_dir'] = self.cardinal_directions[round(self.sensors_user_av[constants.SENSOR_USER_WIND_DIR] / (360 / (len(self.cardinal_directions) - 1)))]
        except IndexError:
            logger.error('Unable to calculate wind direction')
            label_data['wind_dir'] = 'Error'


        label_data['custom_1'] = str(custom_hook_data.get('custom_1', ''))
        label_data['custom_2'] = str(custom_hook_data.get('custom_2', ''))
        label_data['custom_3'] = str(custom_hook_data.get('custom_3', ''))
        label_data['custom_4'] = str(custom_hook_data.get('custom_4', ''))
        label_data['custom_5'] = str(custom_hook_data.get('custom_5', ''))
        label_data['custom_6'] = str(custom_hook_data.get('custom_6', ''))
        label_data['custom_7'] = str(custom_hook_data.get('custom_7', ''))
        label_data['custom_8'] = str(custom_hook_data.get('custom_8', ''))
        label_data['custom_9'] = str(custom_hook_data.get('custom_9', ''))


        ### add code here to populate the custom_# data slots
        #label_data['custom_1'] = 'Foo Bar'
        #label_data['custom_2'] = ''
        #label_data['custom_3'] = ''
        #label_data['custom_4'] = ''
        #label_data['custom_5'] = ''
        #label_data['custom_6'] = ''
        #label_data['custom_7'] = ''
        #label_data['custom_8'] = ''
        #label_data['custom_9'] = ''


        image_label = image_label_tmpl.format(**label_data)  # fill in the data


        # Add moon mode indicator
        if self.night_av[constants.NIGHT_MOONMODE]:
            image_label += '\n* Moon Mode *'


        # Add eclipse indicator
        if self.astrometric_data['sun_moon_sep'] < 1.25 and self.night_av[constants.NIGHT_NIGHT]:
            # Lunar eclipse (earth's penumbra is large)
            image_label += '\n* LUNAR ECLIPSE *'

        if self.astrometric_data['sun_moon_sep'] > 179.0 and not self.night_av[constants.NIGHT_NIGHT]:
            # Solar eclipse
            image_label += '\n* SOLAR ECLIPSE *'


        # add extra text to image
        extra_text_lines = self.get_extra_text()
        if extra_text_lines:
            logger.info('Adding extra text from %s', self.config['IMAGE_EXTRA_TEXT'])

            for line in extra_text_lines:
                image_label += '\n{0:s}'.format(line)


        # aircraft lines
        adsb_aircraft_lines = self.get_adsb_aircraft_text(adsb_aircraft_list)
        if adsb_aircraft_lines:
            #logger.info('Adding aircraft text')

            for line in adsb_aircraft_lines:
                image_label += '\n{0:s}'.format(line)


        # satellite tracking lines
        satellite_tracking_lines = self.get_satellite_tracking_text()
        if satellite_tracking_lines:
            #logger.info('Adding satellite text')

            for line in satellite_tracking_lines:
                image_label += '\n{0:s}'.format(line)


        return image_label


    def label_image(self, adsb_aircraft_list=[], custom_hook_data={}):
        # this needs to be enabled during focus mode


        # Reset per-image label bounds before drawing this image's labels.
        self.chart_label_bounds = []
        self.label_position_dimensions = None
        self.label_position_image_dimensions = None
        self.label_group_bounds = {}
        self._active_label_group_bounds = None
        self._label_group_index = 0

        # set initial values
        self.text_color_rgb = list(self.config['TEXT_PROPERTIES']['FONT_COLOR'])
        self.text_xy = [int(self.config['TEXT_PROPERTIES']['FONT_X']), int(self.config['TEXT_PROPERTIES']['FONT_Y'])]
        self.text_anchor_pillow = 'la'  # Pillow: left-ascender
        self.text_size_pillow = int(self.config['TEXT_PROPERTIES']['PIL_FONT_SIZE'])
        self.text_font_height = int(self.config['TEXT_PROPERTIES']['FONT_HEIGHT'])


        i_ref = self.getLatestImage()

        # Labels are enabled by default
        image_label_system = self.config.get('IMAGE_LABEL_SYSTEM', 'pillow')

        if image_label_system == 'opencv':
            self._label_image_opencv(i_ref, adsb_aircraft_list, custom_hook_data)
        elif image_label_system == 'pillow':
            self._label_image_pillow(i_ref, adsb_aircraft_list, custom_hook_data)
        else:
            logger.warning('Image labels disabled')
            return


    def cardinal_dirs_label(self):
        if self.focus_mode:
            return

        if not self.config.get('CARDINAL_DIRS', {}).get('ENABLE'):
            return

        self.image = self._cardinal_dirs_label.main(self.image)


    def orb_image(self):
        # Disabled when focus mode is enabled
        if self.focus_mode:
            return

        orb_mode = self.config.get('ORB_PROPERTIES', {}).get('MODE', 'ha')
        if orb_mode == 'off':
            # orbs disabled
            return


        i_ref = self.getLatestImage()

        self._image_orb_opencv(i_ref)


    def _image_orb_opencv(self, i_ref):
        image_height, image_width = self.image.shape[:2]


        utcnow = datetime.now(tz=timezone.utc)  # ephem expects UTC dates
        #utcnow = datetime.now(tz=timezone.utc) - timedelta(hours=13)  # testing

        obs = ephem.Observer()
        obs.lon = math.radians(self.position_av[constants.POSITION_LONGITUDE])
        obs.lat = math.radians(self.position_av[constants.POSITION_LATITUDE])
        obs.elevation = self.position_av[constants.POSITION_ELEVATION]


        # disable atmospheric refraction calcs
        obs.pressure = 0


        obs.date = utcnow

        sun = ephem.Sun()
        sun.compute(obs)


        moon = ephem.Moon()
        moon.compute(obs)


        ### ORBS
        orb_mode = self.config.get('ORB_PROPERTIES', {}).get('MODE', 'ha')

        self._orb.text_color_rgb = self.text_color_rgb

        if orb_mode == 'ha':
            self._orb.drawOrbsHourAngle_opencv(self.image, utcnow, obs, sun, moon)
        elif orb_mode == 'az':
            self._orb.drawOrbsAzimuth_opencv(self.image, utcnow, obs, sun, moon)
        elif orb_mode == 'alt':
            self._orb.drawOrbsAltitude_opencv(self.image, utcnow, obs, sun, moon)
        elif orb_mode == 'off':
            # orbs disabled
            pass
        else:
            logger.error('Unknown orb display mode: %s', orb_mode)


    def _label_image_opencv(self, i_ref, adsb_aircraft_list, custom_hook_data):
        image_height, image_width = self.image.shape[:2]


        # Disabled when focus mode is enabled
        if self.focus_mode:
            logger.warning('Focus mode enabled, labels disabled')

            # indicate focus mode is enabled in indi-allsky
            self.drawText_opencv(
                self.image,
                'Focus Mode',
                tuple(self.image_xy),
                tuple(self.text_color_bgr),
            )

            self.image_xy = [image_width - 250, image_height - 10]
            self.drawText_opencv(
                self.image,
                i_ref.exp_date.strftime('%H:%M:%S'),
                tuple(self.image_xy),
                tuple(self.text_color_bgr),
            )

            return


        image_label = self.get_image_label(i_ref, adsb_aircraft_list, custom_hook_data)
        label_lines = image_label.split('\n')
        self._applyLabelPosition(label_lines, image_width, image_height, 'opencv')


        for line in label_lines:
            # Preserve the renderer's original column-zero directive syntax.
            if line.startswith('#'):
                if re.search(r'xy:\s*-?\d+\s*,\s*-?\d+', line, re.IGNORECASE):
                    self._startLabelGroup()
                self._processLabelComment(line)
                continue

            self.drawText_opencv(
                self.image,
                line,
                tuple(self.text_xy),
                tuple(self.text_color_bgr),
            )

            self._text_next_line()


    def _startLabelGroup(self):
        """Begin a separately positioned text group at a legacy #xy directive."""
        self._label_group_index = getattr(self, '_label_group_index', 0) + 1
        group_id = 'text_' + str(self._label_group_index)
        self.label_group_bounds[group_id] = []
        self._active_label_group_bounds = self.label_group_bounds[group_id]


    def _recordLabelBounds(self, bounds):
        self.chart_label_bounds.append(bounds)
        if self._active_label_group_bounds is not None:
            self._active_label_group_bounds.append(bounds)


    def getLabelGroupBounds(self):
        """Return the union of rendered text bounds for each #xy-positioned group."""
        result = {}
        for group_id, bounds in self.label_group_bounds.items():
            if not bounds:
                continue
            result[group_id] = [
                min(item[0] for item in bounds),
                min(item[1] for item in bounds),
                max(item[2] for item in bounds) - min(item[0] for item in bounds),
                max(item[3] for item in bounds) - min(item[1] for item in bounds),
            ]
        return result


    def drawText_opencv(self, data, text, pt, color_bgr):
        fontFace = getattr(cv2, self.config['TEXT_PROPERTIES']['FONT_FACE'])
        lineType = getattr(cv2, self.config['TEXT_PROPERTIES']['FONT_AA'])

        if text:
            (width, height), baseline = cv2.getTextSize(
                text, fontFace, self.config['TEXT_PROPERTIES']['FONT_SCALE'],
                self.config['TEXT_PROPERTIES']['FONT_THICKNESS'] + int(self.config['TEXT_PROPERTIES']['FONT_OUTLINE']))
            self._recordLabelBounds((pt[0], pt[1] - height, pt[0] + width, pt[1] + baseline))

        if self.config['TEXT_PROPERTIES']['FONT_OUTLINE']:
            cv2.putText(
                img=data,
                text=text,
                org=pt,
                fontFace=fontFace,
                color=(0, 0, 0),
                lineType=lineType,
                fontScale=self.config['TEXT_PROPERTIES']['FONT_SCALE'],
                thickness=self.config['TEXT_PROPERTIES']['FONT_THICKNESS'] + 1,
            )  # black outline
        cv2.putText(
            img=data,
            text=text,
            org=pt,
            fontFace=fontFace,
            color=tuple(color_bgr),
            lineType=lineType,
            fontScale=self.config['TEXT_PROPERTIES']['FONT_SCALE'],
            thickness=self.config['TEXT_PROPERTIES']['FONT_THICKNESS'],
        )


    def _label_image_pillow(self, i_ref, adsb_aircraft_list, custom_hook_data):
        img_rgb = Image.fromarray(cv2.cvtColor(self.image, cv2.COLOR_BGR2RGB))
        image_width, image_height  = img_rgb.size  # backwards from opencv


        if self.config['TEXT_PROPERTIES']['PIL_FONT_FILE'] == 'custom':
            pillow_font_file_p = Path(self.config['TEXT_PROPERTIES']['PIL_FONT_CUSTOM'])
        else:
            pillow_font_file_p = self.font_path.joinpath(self.config['TEXT_PROPERTIES']['PIL_FONT_FILE'])


        draw = ImageDraw.Draw(img_rgb)


        # Disabled when focus mode is enabled
        if self.focus_mode:
            logger.warning('Focus mode enabled, labels disabled')

            # indicate focus mode is enabled in indi-allsky
            self.drawText_pillow(
                draw,
                'Focus Mode',
                pillow_font_file_p,
                self.text_size_pillow,
                tuple(self.text_xy),
                tuple(self.text_color_rgb),
                anchor=self.text_anchor_pillow,
            )

            self.text_xy = [image_width - 300, image_height - (self.text_font_height * 2)]
            self.drawText_pillow(
                draw,
                i_ref.exp_date.strftime('%H:%M:%S'),
                pillow_font_file_p,
                self.text_size_pillow,
                tuple(self.text_xy),
                tuple(self.text_color_rgb),
                anchor=self.text_anchor_pillow,
            )

            # convert back to numpy array
            self.image = cv2.cvtColor(numpy.array(img_rgb), cv2.COLOR_RGB2BGR)

            return


        image_label = self.get_image_label(i_ref, adsb_aircraft_list, custom_hook_data)
        label_lines = image_label.split('\n')
        self._applyLabelPosition(label_lines, image_width, image_height, 'pillow', pillow_font_file_p)


        for line in label_lines:
            # Preserve the renderer's original column-zero directive syntax.
            if line.startswith('#'):
                if re.search(r'xy:\s*-?\d+\s*,\s*-?\d+', line, re.IGNORECASE):
                    self._startLabelGroup()
                self._processLabelComment(line)
                continue


            self.drawText_pillow(
                draw,
                line,
                pillow_font_file_p,
                self.text_size_pillow,
                tuple(self.text_xy),
                tuple(self.text_color_rgb),
                anchor=self.text_anchor_pillow,
            )

            self._text_next_line()


        # convert back to numpy array
        self.image = cv2.cvtColor(numpy.array(img_rgb), cv2.COLOR_RGB2BGR)


    def drawText_pillow(self, draw, text, font_file, font_size, pt, color_rgb, anchor='la'):
        font = ImageFont.truetype(str(font_file), font_size)

        if self.config['TEXT_PROPERTIES']['FONT_OUTLINE']:
            # black outline
            stroke_width = 4
        else:
            stroke_width = 0

        if text:
            self._recordLabelBounds(draw.textbbox(pt, text, font=font, stroke_width=stroke_width, anchor=anchor))

        draw.text(
            pt,
            text,
            fill=color_rgb,
            font=font,
            stroke_width=stroke_width,
            stroke_fill=(0, 0, 0),
            anchor=anchor,
        )


    def get_extra_text(self):
        if not self.config.get('IMAGE_EXTRA_TEXT'):
            return list()


        image_extra_text_p = Path(self.config['IMAGE_EXTRA_TEXT'])

        try:
            if not image_extra_text_p.exists():
                logger.error('%s does not exist', image_extra_text_p)
                return list()


            if not image_extra_text_p.is_file():
                logger.error('%s is not a file', image_extra_text_p)
                return list()


            # Sanity check
            if image_extra_text_p.stat().st_size > 10000:
                logger.error('%s is too large', image_extra_text_p)
                return list()

        except PermissionError as e:
            logger.error(str(e))
            return list()


        try:
            with io.open(str(image_extra_text_p), 'r', encoding='utf-8') as image_extra_text_f:
                extra_lines = [x.rstrip() for x in image_extra_text_f.readlines()]
        except PermissionError as e:
            logger.error('Permission Error: %s', str(e))
            return list()


        #logger.info('Extra text: %s', extra_lines)

        return extra_lines


    def get_adsb_aircraft_text(self, adsb_aircraft_list):
        if not self.config.get('ADSB', {}).get('ENABLE'):
            return list()

        if not self.config.get('ADSB', {}).get('LABEL_ENABLE'):
            return list()


        aircraft_lines = []


        for line in self.config.get('ADSB', {}).get('IMAGE_LABEL_TEMPLATE_PREFIX', '').splitlines():
            aircraft_lines.append(line)


        label_limit = self.config.get('ADSB', {}).get('LABEL_LIMIT', 10)
        aircraft_tmpl = self.config.get('ADSB', {}).get('AIRCRAFT_LABEL_TEMPLATE', '')
        for i in range(label_limit):
            try:
                aircraft_data = adsb_aircraft_list[i].copy()
            except IndexError:
                # no more aircraft
                break


            if not aircraft_data['squawk']:
                aircraft_data['squawk'] = ''

            if not aircraft_data['flight']:
                aircraft_data['flight'] = ''

            if not aircraft_data['hex']:
                aircraft_data['hex'] = ''

            try:
                aircraft_data['dir'] = self.cardinal_directions[round(aircraft_data['az'] / 22.5)]
            except IndexError:
                logger.error('Unable to calculate aircraft direction')
                aircraft_data['dir'] = 'Error'


            line = aircraft_tmpl.format(**aircraft_data)

            for x in line.split('\\n'):  # new line is not an escape character in template
                aircraft_lines.append(x)


        return aircraft_lines


    def get_satellite_tracking_text(self):
        if not self.config.get('SATELLITE_TRACK', {}).get('ENABLE'):
            return list()

        if not self.config.get('SATELLITE_TRACK', {}).get('LABEL_ENABLE'):
            return list()

        if not self.config.get('SATELLITE_TRACK', {}).get('DAYTIME_TRACK') and not self.night_av[constants.NIGHT_NIGHT]:
            return list()


        #sat_track_start = time.time()


        utcnow = datetime.now(tz=timezone.utc)  # ephem expects UTC dates
        #utcnow = datetime.now(tz=timezone.utc) - timedelta(hours=13)  # testing

        obs = ephem.Observer()
        obs.lon = math.radians(self.position_av[constants.POSITION_LONGITUDE])
        obs.lat = math.radians(self.position_av[constants.POSITION_LATITUDE])
        obs.elevation = self.position_av[constants.POSITION_ELEVATION]


        # disable atmospheric refraction calcs
        obs.pressure = 0


        obs.date = utcnow


        # there may be multiple satellites of the same name, usually pieces of the same rocket
        sat_entries = IndiAllSkyDbTleDataTable.query\
            .filter(IndiAllSkyDbTleDataTable.group == constants.SATELLITE_VISUAL)\
            .order_by(IndiAllSkyDbTleDataTable.id.desc())\
            .limit(300)  # 300 is a sanity check


        satellite_lines = []

        for line in self.config.get('SATELLITE_TRACK', {}).get('IMAGE_LABEL_TEMPLATE_PREFIX', '').splitlines():
            satellite_lines.append(line)


        alt_deg_min = self.config.get('SATELLITE_TRACK', {}).get('ALT_DEG_MIN', 20)
        label_limit = self.config.get('SATELLITE_TRACK', {}).get('LABEL_LIMIT', 10)
        satellite_tmpl = self.config.get('SATELLITE_TRACK', {}).get('SAT_LABEL_TEMPLATE', '')


        sat_list = list()
        for sat_entry in sat_entries:

            try:
                sat = ephem.readtle(sat_entry.title, sat_entry.line1, sat_entry.line2)
            except ValueError as e:
                logger.error('Satellite TLE data error: %s', str(e))
                continue


            sat.compute(obs)


            if sat.eclipsed:
                continue


            sat_alt = math.degrees(sat.alt)

            if sat_alt < alt_deg_min:
                continue


            sat_sublat = math.degrees(sat.sublat)
            sat_sublong = math.degrees(sat.sublong)

            sat_data = {
                'title'     : sat_entry.title.rstrip(),
                'alt'       : sat_alt,
                'az'        : math.degrees(sat.az),
                'elevation' : sat.elevation / 1000,
                'mag'       : sat.mag,
                'sublat'    : sat_sublat,
                'latitude'  : sat_sublat,  # alias
                'sublong'   : sat_sublong,
                'longitude' : sat_sublong,  # alias
                'range'     : sat.range / 1000,
                'range_velocity' : sat.range_velocity / 1000,
            }


            try:
                sat_data['dir'] = self.cardinal_directions[round(sat_data['az'] / 22.5)]
            except IndexError:
                logger.error('Unable to calculate aircraft direction')
                sat_data['dir'] = 'Error'


            sat_list.append(sat_data)


        #sat_track_elapsed_s = time.time() - sat_track_start
        #logger.info('Satellite tracking in %0.4f s', sat_track_elapsed_s)


        # sort by highest satellites
        sorted_sat_list = sorted(sat_list, key=lambda x: x['alt'], reverse=True)


        for i in range(label_limit):
            try:
                sat_data = sorted_sat_list[i]
            except IndexError:
                # no more satellites
                break


            line = satellite_tmpl.format(**sat_data)

            for x in line.split('\\n'):  # new line is not an escape character in template
                satellite_lines.append(x)


        return satellite_lines


    def _text_next_line(self):
        text_xy = self.text_xy

        text_xy[1] += self.text_font_height

        self.text_xy = text_xy

        return text_xy


    def _parseLabelPositionDirective(self, lines):
        """Return the free-position directive, or False for legacy positioning."""
        legacy_directive = re.compile(
            r"^#\s*" + IMAGE_LABEL_LEGACY_DIRECTIVE_PATTERN + r"\s*$",
            re.IGNORECASE,
        )
        if any(legacy_directive.fullmatch(line) for line in lines):
            return False

        position_pattern = re.compile(
            r'^#\s*' + IMAGE_LABEL_POSITION_DIRECTIVE + r'\s*:\s*'
            r'(' + IMAGE_LABEL_POSITION_PATTERN + r'|\d{1,4}\s*,\s*\d{1,4})\s*$',
            re.IGNORECASE,
        )
        for line in lines:
            match = position_pattern.fullmatch(line)
            if match:
                return match.group(1).lower()

        return None

    def _measureImageLabelBlock(self, lines, renderer, font_file):
        """Measure rendered label lines using the active Pillow or OpenCV font."""
        line_metrics = []
        current_font_size = int(self.text_size_pillow)
        current_line_height = int(self.text_font_height)

        if renderer == 'opencv':
            font_face = getattr(cv2, self.config['TEXT_PROPERTIES']['FONT_FACE'])
            scale = self.config['TEXT_PROPERTIES']['FONT_SCALE']
            thickness = self.config['TEXT_PROPERTIES']['FONT_THICKNESS']
            if self.config['TEXT_PROPERTIES']['FONT_OUTLINE']:
                thickness += 1
        else:
            stroke_width = 4 if self.config['TEXT_PROPERTIES']['FONT_OUTLINE'] else 0
            font_cache = {}

        for line in lines:
            if line.startswith('#'):
                size_match = re.search(r'size:(?P<size>\d+)', line, re.IGNORECASE)
                if size_match:
                    current_font_size = int(size_match.group('size'))
                    current_line_height = current_font_size
                continue
            if not line:
                line_metrics.append((0, 0, current_line_height))
                continue

            if renderer == 'opencv':
                (width, height), baseline = cv2.getTextSize(line, font_face, scale, thickness)
                effective_line_height = max(current_line_height, height + baseline)
            else:
                font = font_cache.get(current_font_size)
                if font is None:
                    font = ImageFont.truetype(str(font_file), current_font_size)
                    font_cache[current_font_size] = font
                box = font.getbbox(line, stroke_width=stroke_width)
                width = box[2] - box[0]
                height = box[3] - box[1]
                effective_line_height = max(current_line_height, height + stroke_width * 2)
            line_metrics.append((width, height, effective_line_height))

        if not line_metrics:
            return None

        block_width = max(item[0] for item in line_metrics)
        block_height = sum(item[2] for item in line_metrics)
        y_offset = max(item[1] for item in line_metrics) if renderer == 'opencv' else 0
        return block_width, block_height, y_offset


    def _placeImageLabelBlock(self, position, block_width, block_height, y_offset, image_width, image_height):
        """Calculate and store the label block's production-image coordinates."""
        if ',' in position:
            x_value, y_value = (int(value.strip()) for value in position.split(',', 1))
            if x_value > 1000 or y_value > 1000:
                logger.warning('Ignoring out-of-range image label position: %s', position)
                return
            max_x = max(0, image_width - block_width)
            max_y = max(0, image_height - block_height)
            x = round(max_x * x_value / 1000)
            y = round(max_y * y_value / 1000) + y_offset
        else:
            margin = max(
                IMAGE_LABEL_MIN_MARGIN_PX,
                int(min(image_width, image_height) * IMAGE_LABEL_MARGIN_RATIO),
            )
            vertical, horizontal = position.split('-')
            if horizontal == 'left':
                x = margin
            elif horizontal == 'center':
                x = max(margin, (image_width - block_width) // 2)
            else:
                x = max(margin, image_width - margin - block_width)
            if vertical == 'top':
                y = margin + y_offset
            elif vertical == 'middle':
                y = max(margin, (image_height - block_height) // 2) + y_offset
            else:
                y = max(margin, image_height - margin - block_height) + y_offset

        label_top = y - y_offset
        chart_bounds = self.chart_bounds
        if chart_bounds:
            chart_x, chart_y, chart_width, chart_height = chart_bounds
            if (
                x < chart_x + chart_width
                and x + block_width > chart_x
                and label_top < chart_y + chart_height
                and label_top + block_height > chart_y
            ):
                logger.warning('Image label overlaps Lightgraph at configured position')

        self.label_position_bounds = [int(x), int(label_top), int(block_width), int(block_height)]
        self.text_xy = [int(x), int(y)]


    def _applyLabelPosition(self, lines, image_width, image_height, renderer, font_file=None):
        """Measure and position the complete label block from its configured directive."""
        self.label_position_dimensions = None
        self.label_position_image_dimensions = None
        self.label_position_bounds = None

        position = self._parseLabelPositionDirective(lines)
        if position is False:
            return
        if position is None and not self.config.get('_OVERLAY_PREVIEW'):
            return

        measurements = self._measureImageLabelBlock(lines, renderer, font_file)
        if measurements is None:
            return

        block_width, block_height, y_offset = measurements
        self.label_position_dimensions = [int(block_width), int(block_height)]
        self.label_position_image_dimensions = [int(image_width), int(image_height)]

        if position is None:
            label_top = self.text_xy[1] - y_offset
            self.label_position_bounds = [
                int(self.text_xy[0]), int(label_top), int(block_width), int(block_height),
            ]
            return

        self._placeImageLabelBlock(
            position, block_width, block_height, y_offset, image_width, image_height,
        )


    def _processLabelComment(self, line):
        # text color and location can be updated here

        m_color = re.search(r'color:(?P<red>\d{1,3}),(?P<green>\d{1,3}),(?P<blue>\d{1,3})', line, re.IGNORECASE)
        if m_color:
            color_data = m_color.groupdict()
            self.text_color_rgb = [color_data['red'], color_data['green'], color_data['blue']]


        m_xy = re.search(r'xy:(?P<x>\-?\d+),(?P<y>\-?\d+)', line, re.IGNORECASE)
        if m_xy:
            xy_data = m_xy.groupdict()
            self.text_xy = [xy_data['x'], xy_data['y']]


        m_anchor = re.search(r'anchor:(?P<anchor>[a-z][a-z])', line, re.IGNORECASE)
        if m_anchor:
            anchor_data = m_anchor.groupdict()
            self.text_anchor_pillow = str(anchor_data['anchor']).lower()


        m_size = re.search(r'size:(?P<size>\d+)', line, re.IGNORECASE)
        if m_size:
            size_data = m_size.groupdict()
            self.text_size_pillow = int(size_data['size'])
            self.text_font_height = int(size_data['size'])  # increase spacing


    def stretch(self):
        if self.focus_mode:
            # disable processing in focus mode
            return


        if isinstance(self._stretch_o, type(None)):
            return


        if self.night_av[constants.NIGHT_NIGHT]:
            # night
            if self.night_av[constants.NIGHT_MOONMODE] and not self.config.get('IMAGE_STRETCH', {}).get('MOONMODE'):
                return
        else:
            # daytime
            if not self.config.get('IMAGE_STRETCH', {}).get('DAYTIME'):
                return


        i_ref = self.getLatestImage()


        stretched_image = self._stretch(i_ref)


        if self.config.get('IMAGE_STRETCH', {}).get('SPLIT'):
            self.image = self.splitscreen(self.image, stretched_image)
            return


        self.image = stretched_image


    def _stretch(self, i_ref):
        return self._stretch_o.stretch(self.image, self.max_bit_depth, i_ref.binning)


    def fish2pano_warpPolar(self, binning):
        #fish2pano_start = time.time()

        image_height, image_width = self.image.shape[:2]

        x_offset = int(self.config.get('LENS_OFFSET_X', 0) / binning)
        y_offset = int(self.config.get('LENS_OFFSET_Y', 0) / binning)
        image_circle = int(self.config.get('FISH2PANO', {}).get('DIAMETER', 3000) / binning)

        recenter_width = image_width + (abs(x_offset) * 2)
        recenter_height = image_height + (abs(y_offset) * 2)
        #logger.info('New: %d x %d', recenter_width, recenter_height)


        recenter_image = numpy.zeros([recenter_height, recenter_width, 3], dtype=numpy.uint8)
        recenter_image[
            int((recenter_height / 2) - (image_height / 2) + y_offset):int((recenter_height / 2) + (image_height / 2) + y_offset),
            int((recenter_width / 2) - (image_width / 2) - x_offset):int((recenter_width / 2) + (image_width / 2) - x_offset),
        ] = self.image  # recenter the image circle in the new image


        angle = self.config.get('FISH2PANO', {}).get('ROTATE_ANGLE', 0)
        if angle:
            center_x = int(recenter_width / 2)
            center_y = int(recenter_height / 2)

            rot = cv2.getRotationMatrix2D((center_x, center_y), int(angle), 1.0)

            abs_cos = abs(rot[0, 0])
            abs_sin = abs(rot[0, 1])

            bound_w = int(recenter_height * abs_sin + recenter_width * abs_cos)
            bound_h = int(recenter_height * abs_cos + recenter_width * abs_sin)

            rot[0, 2] += bound_w / 2 - center_x
            rot[1, 2] += bound_h / 2 - center_y

            rotated_image = cv2.warpAffine(recenter_image, rot, (bound_w, bound_h))
        else:
            rotated_image = recenter_image


        #cv2.imwrite('/tmp/rot_fish2pano.jpg', rotated_image, [cv2.IMWRITE_JPEG_QUALITY, 90])  # debugging


        rot_height, rot_width = rotated_image.shape[:2]


        center_x = int(rot_width / 2)
        center_y = int(rot_height / 2)

        radius = int(image_circle / 2)
        scale = self.config.get('FISH2PANO', {}).get('SCALE', 0.3)


        img_pano = cv2.warpPolar(
            rotated_image,
            (int(radius * scale), int((2 * math.pi * radius) * scale)),
            (center_x, center_y),
            radius,
            cv2.WARP_POLAR_LINEAR | cv2.WARP_FILL_OUTLIERS,
        )


        img_pano = cv2.rotate(img_pano, cv2.ROTATE_90_CLOCKWISE)


        pano_height, pano_width = img_pano.shape[:2]
        mod_height = pano_height % 2
        mod_width = pano_width % 2

        if mod_height or mod_width:
            # width and height need to be divisible by 2 for timelapse
            crop_width = pano_width - mod_width

            img_pano = img_pano[
                mod_height:pano_height,  # trim the top
                0:crop_width,
            ]


        # this logic is reversed due to changes between fish2pano to opencv warpPolar
        if not self.config.get('FISH2PANO', {}).get('FLIP_H'):
            img_pano = cv2.flip(img_pano, 1)


        #fish2pano_elapsed_s = time.time() - fish2pano_start
        #logger.info('Panorama in %0.4f s', fish2pano_elapsed_s)

        # original image not replaced
        return img_pano


    def fish2pano(self, binning):
        return self.fish2pano_warpPolar(binning)


    def fish2pano_cardinal_dirs_label(self, pano_data):
        if not self.config.get('CARDINAL_DIRS', {}).get('ENABLE'):
            return pano_data

        return self._cardinal_dirs_label.panorama_label(pano_data)


    def circular_display(self, binning):
        return self._circular_display(binning)


    def _circular_display(self, binning):
        logger.info('Cropping to image circle for circular display')
        image_height, image_width = self.image.shape[:2]

        x_offset = int(self.config.get('LENS_OFFSET_X', 0) / binning)
        y_offset = int(self.config.get('LENS_OFFSET_Y', 0) / binning)
        image_circle_diameter = int(self.config.get('CIRCULAR_DISPLAY', {}).get('IMAGE_CIRCLE_DIAMETER', 3500) / binning)


        border_color_bgr = [0, 0, 0]  # rgb
        #border_color_bgr.reverse()


        if image_width + (abs(x_offset) * 2) < image_circle_diameter + (abs(x_offset) * 2):
            new_width = image_circle_diameter + (abs(x_offset) * 2)
        else:
            new_width = image_width + (abs(x_offset) * 2)


        if image_height + (abs(y_offset) * 2) < image_circle_diameter + (abs(y_offset) * 2):
            new_height = image_circle_diameter + (abs(y_offset) * 2)
        else:
            new_height = image_height + (abs(y_offset) * 2)


        #logger.info('New size: %sx%s', new_width, new_height)
        new_image = numpy.full([new_height, new_width, 3], border_color_bgr, dtype=numpy.uint8)


        new_center_x = int(new_width / 2)
        new_center_y = int(new_height / 2)

        # recenter the image using the offsets
        x = int((new_center_x - (image_width / 2)) + (x_offset * -1))
        y = int((new_center_y - (image_height / 2)) - (y_offset * -1))
        #logger.info('X: %d, Y: %d', x, y)

        new_image[
            y:y + image_height,
            x:x + image_width,
        ] = self.image


        radius = int(image_circle_diameter / 2)
        new_image_center_x = int(new_width / 2)
        new_image_center_y = int(new_height / 2)


        circular_image = new_image[
            new_image_center_y - radius:new_image_center_y + radius,
            new_image_center_x - radius:new_image_center_x + radius,
        ]


        new_height, new_width = circular_image.shape[:2]
        #logger.info('New circular image size: %d x %d', new_width, new_height)


        resolution_xy = self.config.get('CIRCULAR_DISPLAY', {}).get('RESOLUTION', 800)

        return cv2.resize(circular_image, (resolution_xy, resolution_xy), interpolation=cv2.INTER_AREA)


    def moon_overlay(self):
        if self.focus_mode:
            return


        if not self.config.get('MOON_OVERLAY', {}).get('ENABLE', True):
            return

        self._moon_overlay.apply(self.image, self.astrometric_data['moon_cycle'], self.astrometric_data['moon_phase'])


    def lightgraph_overlay(self):
        if self.focus_mode:
            return


        if not self.config.get('LIGHTGRAPH_OVERLAY', {}).get('ENABLE', True):
            return

        return self._lightgraph_overlay.apply(self.image)


    def image_overlay(self):
        if self.focus_mode:
            return


        if not self.config.get('IMAGE_OVERLAY', {}).get('ENABLE', True):
            return

        self._image_overlay_o.apply(self.image)


    def add_border(self):
        if self.focus_mode:
            return


        top = self.config.get('IMAGE_BORDER', {}).get('TOP', 0)
        left = self.config.get('IMAGE_BORDER', {}).get('LEFT', 0)
        right = self.config.get('IMAGE_BORDER', {}).get('RIGHT', 0)
        bottom = self.config.get('IMAGE_BORDER', {}).get('BOTTOM', 0)


        if not top and not left and not right and not bottom:
            return


        self.image = self._add_border(top, left, right, bottom)

        # Logo bounds are used by the composition editor to place its drag
        # handle. The logo is composited before the border is added, so keep
        # those bounds in the final image coordinate system as well.
        if self.logo_overlay_bounds:
            x, y, width, height = self.logo_overlay_bounds
            self.logo_overlay_bounds = (x + left, y + top, width, height)


    def _add_border(self, top, left, right, bottom):
        border_color_bgr = list(self.config.get('IMAGE_BORDER', {}).get('COLOR', [0, 0, 0]))
        border_color_bgr.reverse()


        image_height, image_width = self.image.shape[:2]

        new_height = image_height + top + bottom
        new_width = image_width + left + right


        new_image = numpy.full([new_height, new_width, 3], border_color_bgr, dtype=numpy.uint8)

        new_image[
            top:top + image_height,
            left:left + image_width,
        ] = self.image


        return new_image


    def colormap(self):
        if self.focus_mode:
            return


        colormap_str = self.config.get('IMAGE_COLORMAP')
        if not colormap_str:
            return


        if len(self.image.shape) == 2:
            # mono
            data_mono = self.image
        else:
            data_mono = cv2.cvtColor(self.image, cv2.COLOR_BGR2GRAY)


        data_min = data_mono.min()
        data_max = data_mono.max()


        image_remapped = (((data_mono - data_min) / (data_max - data_min)) * 255).astype(numpy.uint8)

        try:
            colormap = getattr(cv2, colormap_str)

            logger.warning('Applying %s colormap to image', colormap_str)
            image_colormapped = cv2.applyColorMap(image_remapped, colormap)
        except AttributeError:
            logger.error('Unknown OpenCV colormap: %s', colormap_str)
            return


        self.image = image_colormapped


    def realtimeKeogramUpdate(self):
        if self.focus_mode:
            return

        image_height, image_width = self.image.shape[:2]


        if isinstance(self.realtime_keogram_data, type(None)):
            # load stored data
            try:
                self.realtime_keogram_data, self.realtime_keogram_timestamps = self.realtimeKeogramDataLoad()
            except ValueError:
                logger.error('Invalid numpy data for realtime keogram')

                if self._keogram_store_p.exists():
                    self._keogram_store_p.unlink()

                if self._keogram_store_metadata_p.exists():
                    self._keogram_store_metadata_p.unlink()
            except EOFError:
                logger.error('Invalid numpy data for realtime keogram')

                if self._keogram_store_p.exists():
                    self._keogram_store_p.unlink()

                if self._keogram_store_metadata_p.exists():
                    self._keogram_store_metadata_p.unlink()
            except FileNotFoundError:
                logger.error('Realtime keogram data files missing')

                if self._keogram_store_p.exists():
                    self._keogram_store_p.unlink()

                if self._keogram_store_metadata_p.exists():
                    self._keogram_store_metadata_p.unlink()


        try:
            self._keogram_gen.processImage(self.image, int(time.time()))
        except KeogramMismatchException as e:
            logger.error('Error processing keogram image: %s', str(e))
            self.realtime_keogram_data = None
            self.realtime_keogram_timestamps = list()

            if self._keogram_store_p.exists():
                # remove any existing data store
                self._keogram_store_p.unlink()

            if self._keogram_store_metadata_p.exists():
                self._keogram_store_metadata_p.unlink()

            return


        max_entries = self.config.get('REALTIME_KEOGRAM', {}).get('MAX_ENTRIES', 1000)
        while self.realtime_keogram_data.shape[1] > max_entries:
            self.realtime_keogram_data = numpy.delete(self.realtime_keogram_data, 0, 1)

        # timestamps might not be populated if numpy data loaded from file
        while len(self.realtime_keogram_timestamps) > max_entries:
            self.realtime_keogram_timestamps.pop(0)


    def realtimeKeogramDataLoad(self):
        logger.info('Loading stored realtime keogram data')
        with io.open(str(self._keogram_store_p), 'r+b') as f_numpy:
            keogram_data = numpy.load(f_numpy)


        with io.open(str(self._keogram_store_metadata_p), 'r+b') as f_numpy:
            keogram_metadata = numpy.load(f_numpy)


        #logger.info('Keogram shape: %s, timestamps %s', keogram_data.shape, keogram_metadata.shape)
        keogram_timestamps = keogram_metadata[0]


        return keogram_data, keogram_timestamps

    def realtimeKeogramDataSave(self):
        if isinstance(self.realtime_keogram_data, type(None)):
            logger.warning('Realtime keogram data is empty')
            return


        logger.info('Storing realtime keogram data')
        with io.open(str(self._keogram_store_p), 'w+b') as f_numpy:
            numpy.save(f_numpy, self.realtime_keogram_data)


        # Allow multiple datapoints
        keogram_metadata = numpy.array([
            self.realtime_keogram_timestamps,
        ], dtype=numpy.uint32)

        with io.open(str(self._keogram_store_metadata_p), 'w+b') as f_numpy:
            numpy.save(f_numpy, numpy.array(keogram_metadata, dtype=numpy.uint32))


    def realtimeKeogramApplyLabels(self, data):
        return self._keogram_gen.applyLabels(data)


    def _load_detection_mask(self):
        mask_data_dict = dict()
        for x in set(self.binning_av):
            # populate initial values
            mask_data_dict[x] = None


        detect_mask = self.config.get('DETECT_MASK', '')

        if not detect_mask:
            logger.warning('No detection mask defined')
            return mask_data_dict


        detect_mask_p = Path(detect_mask)

        try:
            if not detect_mask_p.exists():
                logger.error('%s does not exist', detect_mask_p)
                return mask_data_dict


            if not detect_mask_p.is_file():
                logger.error('%s is not a file', detect_mask_p)
                return mask_data_dict

        except PermissionError as e:
            logger.error(str(e))
            return mask_data_dict

        mask_data = cv2.imread(str(detect_mask_p), cv2.IMREAD_GRAYSCALE)  # mono
        if isinstance(mask_data, type(None)):
            logger.error('%s is not a valid image', detect_mask_p)
            return mask_data_dict


        logger.warning('Loaded detection mask: %s', detect_mask_p)


        # create mask for each binning setting
        for binning in mask_data_dict.keys():
            if binning == 1:
                ### any intermediate values will be set to 255
                mask_data_dict[binning] = mask_data.copy()
                mask_data_dict[binning][mask_data_dict[binning] > 0] = 255
            else:
                mask_height, mask_width = mask_data.shape[:2]

                new_mask_height = int(mask_height / binning)
                new_mask_width = int(mask_width / binning)

                mask_data_dict[binning] = cv2.resize(mask_data, (new_mask_width, new_mask_height), interpolation=cv2.INTER_AREA)

                mask_data_dict[binning][mask_data_dict[binning] > 0] = 255


        return mask_data_dict


    def _load_logo_overlay(self, image, binning):
        """Load the logo and fit it to the image canvas (width × height pixels).

        Binning first scales the source logo dimensions to (width / binning,
        height / binning). If that does not match the image canvas, the artwork
        is fitted proportionally and placed on a transparent, canvas-sized image
        so logo placement uses the correct image coordinates.
        """
        logo_overlay = self.config.get('LOGO_OVERLAY', '')

        if not logo_overlay:
            logger.warning('No logo overlay defined')
            return None, None


        logo_overlay_p = Path(logo_overlay)

        try:
            if not logo_overlay_p.exists():
                logger.error('%s does not exist', logo_overlay_p)
                return None, None


            if not logo_overlay_p.is_file():
                logger.error('%s is not a file', logo_overlay_p)
                return None, None

        except PermissionError as e:
            logger.error(str(e))
            return None, None

        overlay_img = cv2.imread(str(logo_overlay_p), cv2.IMREAD_UNCHANGED)
        if isinstance(overlay_img, type(None)):
            logger.error('%s is not a valid image', logo_overlay_p)
            return False, None  # False so the image is not retried


        if binning > 1:
            height, width = overlay_img.shape[:2]
            new_height = int(height / binning)
            new_width = int(width / binning)

            overlay_img = cv2.resize(overlay_img, (new_width, new_height), interpolation=cv2.INTER_AREA)


        try:
            if overlay_img.shape[2] != 4:
                logger.error('%s does not have an alpha channel', logo_overlay_p)
                return False, None  # False so the image is not retried
        except IndexError:
            logger.error('%s does not have an alpha channel', logo_overlay_p)
            return False, None  # False so the image is not retried


        if overlay_img.shape[:2] != image.shape[:2]:
            image_height, image_width = image.shape[:2]
            overlay_img = self._fit_logo_overlay(overlay_img, image_width, image_height)


        overlay_bgr = overlay_img[:, :, :3]
        overlay_alpha = (overlay_img[:, :, 3] / 255).astype(numpy.float32)


        alpha_mask = numpy.dstack((overlay_alpha, overlay_alpha, overlay_alpha))


        return overlay_bgr, alpha_mask


    def _fit_logo_overlay(self, overlay_img, image_width, image_height):
        """Return a logo of any size on a transparent canvas matching the image.

        Artwork drawn for a full image of another resolution is scaled to this
        one, which keeps its placement. Any other logo is shrunk in proportion
        and placed at the middle right, clear of the corner labels.
        """
        canvas = numpy.zeros((image_height, image_width, 4), dtype=overlay_img.dtype)

        visible = overlay_img[:, :, 3] > 0
        visible_x = numpy.flatnonzero(visible.any(axis=0))
        visible_y = numpy.flatnonzero(visible.any(axis=1))
        if visible_x.size == 0:
            return canvas

        source_height, source_width = overlay_img.shape[:2]
        logo_x, logo_y = int(visible_x[0]), int(visible_y[0])
        logo = overlay_img[logo_y:visible_y[-1] + 1, logo_x:visible_x[-1] + 1]
        logo_height, logo_width = logo.shape[:2]

        aspect_ratio = (source_width * image_height) / (source_height * image_width)
        # A mostly opaque image is a logo, even if it has the shape of the image.
        is_full_image = (
            abs(aspect_ratio - 1) <= LOGO_OVERLAY_ASPECT_TOLERANCE
            and numpy.count_nonzero(visible) <= visible.size / 2
        )
        if is_full_image:
            scale_x = image_width / source_width
            scale_y = image_height / source_height
        else:
            scale_x = scale_y = min(
                1.0,
                image_width * LOGO_OVERLAY_MAX_WIDTH_RATIO / logo_width,
                image_height * LOGO_OVERLAY_MAX_HEIGHT_RATIO / logo_height,
            )

        width = min(image_width, max(1, round(logo_width * scale_x)))
        height = min(image_height, max(1, round(logo_height * scale_y)))

        if is_full_image:
            x = min(round(logo_x * scale_x), image_width - width)
            y = min(round(logo_y * scale_y), image_height - height)
        else:
            margin = int(min(image_width, image_height) * LOGO_OVERLAY_MARGIN_RATIO)
            x = max(0, image_width - margin - width)
            y = (image_height - height) // 2

        logger.info(
            'Resizing logo overlay from %dx%d to %dx%d for %dx%d image',
            logo_width, logo_height, width, height, image_width, image_height,
        )

        if (width, height) != (logo_width, logo_height):
            # Weight colors by alpha so the hidden color of transparent pixels
            # does not bleed into the edge of the logo.
            weighted = logo.astype(numpy.float32)
            weighted[:, :, :3] *= weighted[:, :, 3:] / 255
            interpolation = cv2.INTER_AREA if scale_x < 1 else cv2.INTER_LINEAR
            weighted = cv2.resize(weighted, (width, height), interpolation=interpolation)
            weighted[:, :, :3] *= 255 / numpy.maximum(weighted[:, :, 3:], 0.001)
            logo = numpy.clip(numpy.rint(weighted), 0, 255).astype(overlay_img.dtype)

        canvas[y:y + height, x:x + width] = logo

        return canvas


    def _generateAduMask(self, img, binning):
        logger.info('Generating mask based on ADU_ROI')

        image_height, image_width = img.shape[:2]

        # create a black background
        mask = numpy.zeros((image_height, image_width), dtype=numpy.uint8)

        adu_roi = self.config.get('ADU_ROI', [])

        try:
            x1 = int(adu_roi[0] / binning)
            y1 = int(adu_roi[1] / binning)
            x2 = int(adu_roi[2] / binning)
            y2 = int(adu_roi[3] / binning)
        except IndexError:
            logger.warning('Using central ROI for ADU calculations')
            adu_fov_div = self.config.get('ADU_FOV_DIV', 4)
            x1 = int((image_width / 2) - (image_width / adu_fov_div))
            y1 = int((image_height / 2) - (image_height / adu_fov_div))
            x2 = int((image_width / 2) + (image_width / adu_fov_div))
            y2 = int((image_height / 2) + (image_height / adu_fov_div))

        # The white area is what we keep
        cv2.rectangle(
            img=mask,
            pt1=(x1, y1),
            pt2=(x2, y2),
            color=255,  # mono
            thickness=cv2.FILLED,
        )

        self._adu_mask_dict[binning] = mask


    def _generate_image_circle_mask(self, image, binning):
        image_height, image_width = image.shape[:2]


        opacity = self.config['IMAGE_CIRCLE_MASK']['OPACITY']
        if self.config['IMAGE_CIRCLE_MASK']['OUTLINE']:
            logger.warning('Opacity disabled for image circle outline')
            opacity = 0


        background = int(255 * (100 - opacity) / 100)
        #logger.info('Image circle backgound: %d', background)

        channel_mask = numpy.full([image_height, image_width], background, dtype=numpy.uint8)

        center_x = int(image_width / 2) + int(self.config.get('LENS_OFFSET_X', 0) / binning)
        center_y = int(image_height / 2) - int(self.config.get('LENS_OFFSET_Y', 0) / binning)  # minus
        radius = int((self.config['IMAGE_CIRCLE_MASK']['DIAMETER'] / 2) / binning)
        blur = self.config['IMAGE_CIRCLE_MASK']['BLUR']


        # draw a white circle
        cv2.circle(
            img=channel_mask,
            center=(center_x, center_y),
            radius=radius,
            color=255,  # mono
            thickness=cv2.FILLED,
        )


        if blur:
            # blur circle
            channel_mask = cv2.blur(
                src=channel_mask,
                ksize=(blur, blur),
                borderType=cv2.BORDER_DEFAULT,
            )


        channel_alpha = (channel_mask / 255).astype(numpy.float32)

        alpha_mask = numpy.dstack((channel_alpha, channel_alpha, channel_alpha))

        return alpha_mask


class ImageData(object):

    def __init__(
        self,
        config,
        hdulist,
        exposure,
        gain,
        binning,
        exp_date,
        exp_elapsed,
        day_date,
        camera_id,
        camera_name,
        camera_uuid,
        owner,
        location,
        image_bitpix,
        image_bayerpat,
        target_adu,
        detected_camera_name=None,
    ):
        self.config = config

        self._hdulist = hdulist
        self._hole_mask = None

        self._exposure = float(exposure)
        self._gain = float(gain)
        self._binning = int(binning)
        self._exp_date = exp_date
        self._exp_elapsed = exp_elapsed
        self._day_date = day_date
        self._camera_id = camera_id
        self._camera_name = camera_name
        self._detected_camera_name = str(detected_camera_name or '')
        self._camera_uuid = camera_uuid
        self._owner = owner
        self._location = location
        self._image_bitpix = image_bitpix
        self._image_bayerpat = image_bayerpat
        self._target_adu = target_adu

        self._detected_bit_depth = 8  # updated below
        self._calibrated = False
        self._libcamera_black_level = None
        self._asi676mc_repair_result = None
        self._opencv_data = None

        self._kpindex = 0.0
        self._ovation_max = 0
        self._aurora_mag_bt = 0.0
        self._aurora_mag_gsm_bz = 0.0
        self._aurora_plasma_density = 0.0
        self._aurora_plasma_speed = 0.0
        self._aurora_plasma_temp = 0
        self._aurora_n_hemi_gw = 0
        self._aurora_s_hemi_gw = 0

        self._smoke_rating = constants.SMOKE_RATING_NODATA

        self._sqm_value = None
        self._lines = list()
        self._stars = list()

        self._uptime = int(time.time() - psutil.boot_time())

        self.detectBitDepth()


    @property
    def hdulist(self):
        return self._hdulist

    @property
    def hole_mask(self):
        return self._hole_mask

    @hole_mask.setter
    def hole_mask(self, new_hole_mask):
        self._hole_mask = new_hole_mask

    @property
    def exposure(self):
        return self._exposure

    @property
    def gain(self):
        return self._gain

    @property
    def binning(self):
        return self._binning

    @property
    def exp_date(self):
        return self._exp_date

    @property
    def exp_date_utc(self):
        return self._exp_date.astimezone(timezone.utc)

    @property
    def exp_elapsed(self):
        return self._exp_elapsed

    @property
    def day_date(self):
        return self._day_date

    @property
    def camera_id(self):
        return self._camera_id

    @property
    def camera_name(self):
        return self._camera_name

    @property
    def detected_camera_name(self):
        """Return the capture-time device name supplied by the camera worker."""
        return self._detected_camera_name

    @property
    def camera_uuid(self):
        return self._camera_uuid

    @property
    def owner(self):
        return self._owner

    @property
    def location(self):
        return self._location

    @property
    def image_bayerpat(self):
        return self._image_bayerpat

    @property
    def target_adu(self):
        return self._target_adu


    @property
    def detected_bit_depth(self):
        return self._detected_bit_depth

    @detected_bit_depth.setter
    def detected_bit_depth(self, new_detected_bit_depth):
        self._detected_bit_depth = int(new_detected_bit_depth)

    @property
    def calibrated(self):
        return self._calibrated

    @calibrated.setter
    def calibrated(self, new_calibrated):
        self._calibrated = bool(new_calibrated)

    @property
    def asi676mc_repair_result(self):
        """Return JSON-safe detection/repair audit metadata for this frame."""
        return self._asi676mc_repair_result

    @asi676mc_repair_result.setter
    def asi676mc_repair_result(self, new_asi676mc_repair_result):
        """Store detection/repair audit metadata produced before processing."""
        self._asi676mc_repair_result = new_asi676mc_repair_result

    @property
    def libcamera_black_level(self):
        return self._libcamera_black_level

    @libcamera_black_level.setter
    def libcamera_black_level(self, new_libcamera_black_level):
        self._libcamera_black_level = bool(new_libcamera_black_level)


    @property
    def image_bitpix(self):
        return self._image_bitpix

    @image_bitpix.setter
    def image_bitpix(self, new_image_bitpix):
        self._image_bitpix = int(new_image_bitpix)

    @property
    def opencv_data(self):
        return self._opencv_data

    @opencv_data.setter
    def opencv_data(self, new_opencv_data):
        self._opencv_data = new_opencv_data


    @property
    def uptime(self):
        return self._uptime


    @property
    def kpindex(self):
        return self._kpindex

    @kpindex.setter
    def kpindex(self, new_kpindex):
        self._kpindex = float(new_kpindex)

    @property
    def ovation_max(self):
        return self._ovation_max

    @ovation_max.setter
    def ovation_max(self, new_ovation_max):
        self._ovation_max = int(new_ovation_max)

    @property
    def aurora_mag_bt(self):
        return self._aurora_mag_bt

    @aurora_mag_bt.setter
    def aurora_mag_bt(self, new_aurora_mag_bt):
        self._aurora_mag_bt = float(new_aurora_mag_bt)

    @property
    def aurora_mag_gsm_bz(self):
        return self._aurora_mag_gsm_bz

    @aurora_mag_gsm_bz.setter
    def aurora_mag_gsm_bz(self, new_aurora_mag_gsm_bz):
        self._aurora_mag_gsm_bz = float(new_aurora_mag_gsm_bz)

    @property
    def aurora_plasma_density(self):
        return self._aurora_plasma_density

    @aurora_plasma_density.setter
    def aurora_plasma_density(self, new_aurora_plasma_density):
        self._aurora_plasma_density = float(new_aurora_plasma_density)

    @property
    def aurora_plasma_speed(self):
        return self._aurora_plasma_speed

    @aurora_plasma_speed.setter
    def aurora_plasma_speed(self, new_aurora_plasma_speed):
        self._aurora_plasma_speed = float(new_aurora_plasma_speed)

    @property
    def aurora_plasma_temp(self):
        return self._aurora_plasma_temp

    @aurora_plasma_temp.setter
    def aurora_plasma_temp(self, new_aurora_plasma_temp):
        self._aurora_plasma_temp = int(new_aurora_plasma_temp)

    @property
    def aurora_n_hemi_gw(self):
        return self._aurora_n_hemi_gw

    @aurora_n_hemi_gw.setter
    def aurora_n_hemi_gw(self, new_aurora_n_hemi_gw):
        self._aurora_n_hemi_gw = int(new_aurora_n_hemi_gw)

    @property
    def aurora_s_hemi_gw(self):
        return self._aurora_s_hemi_gw

    @aurora_s_hemi_gw.setter
    def aurora_s_hemi_gw(self, new_aurora_s_hemi_gw):
        self._aurora_s_hemi_gw = int(new_aurora_s_hemi_gw)


    @property
    def smoke_rating(self):
        return self._smoke_rating

    @smoke_rating.setter
    def smoke_rating(self, new_smoke_rating):
        self._smoke_rating = int(new_smoke_rating)

    @property
    def sqm_value(self):
        return self._sqm_value

    @sqm_value.setter
    def sqm_value(self, new_sqm_value):
        self._sqm_value = float(new_sqm_value)

    @property
    def lines(self):
        return self._lines

    @lines.setter
    def lines(self, new_lines):
        self._lines = new_lines

    @property
    def stars(self):
        return self._stars

    @stars.setter
    def stars(self, new_stars):
        self._stars = new_stars


    def detectBitDepth(self):
        max_val = int(numpy.amax(self.hdulist[0].data))

        # This method of detecting bit depth can cause the 16->8 bit conversion
        # to stretch too much.  This most commonly happens with very low gains
        # during the day when there are no hot pixels.  This can result in a
        # trippy effect
        if max_val > 16383:
            detected_bit_depth = 16
        elif max_val > 4095:
            detected_bit_depth = 14
        elif max_val > 1023:
            detected_bit_depth = 12
        elif max_val > 255:
            detected_bit_depth = 10
        else:
            detected_bit_depth = 8


        logger.info('Image max value: %d - Detected bit depth: %d', max_val, detected_bit_depth)


        self.detected_bit_depth = detected_bit_depth
