import time
import io
import cv2
import logging
import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from urllib.parse import urlsplit
from .overlay_constants import (
    IMAGE_OVERLAY_DEFAULT_LOAD_INTERVAL_SECONDS, IMAGE_OVERLAY_DEFAULT_FILE_TYPE,
    IMAGE_OVERLAY_DEFAULT_DIMENSION_PX, IMAGE_OVERLAY_DEFAULT_X_OFFSET_PX,
    IMAGE_OVERLAY_DEFAULT_Y_OFFSET_PX, IMAGE_OVERLAY_JPEG_FILE_TYPE,
)

logger = logging.getLogger('indi_allsky')


# Remote image I/O is shared across ImageProcessor instances and never blocks
# apply(), which runs in both preview and capture processing.
_IMAGE_OVERLAY_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='image-overlay')
_IMAGE_OVERLAY_CACHE_LOCK = threading.Lock()
_IMAGE_OVERLAY_CACHE = OrderedDict()
_IMAGE_OVERLAY_WORKERS = set()
_IMAGE_OVERLAY_CACHE_MAX_ENTRIES = 8
_IMAGE_OVERLAY_RETRY_COOLDOWN_SECONDS = 60
_IMAGE_OVERLAY_RETRY_AFTER = {}


class IndiAllSkyImageOverlay(object):
    """Fetch, cache, position, and composite the configured remote image overlay.

    Remote requests are rate-limited by LOAD_INTERVAL; apply() only composites
    the most recently loaded image and reports its rendered image-space bounds.
    """

    REQUEST_TIMEOUT_SECONDS = 10
    MAX_DOWNLOAD_BYTES = 5 * 1024 * 1024

    def __init__(self, config):
        self.config = config

        self.load_interval = self.config.get('IMAGE_OVERLAY', {}).get('LOAD_INTERVAL', IMAGE_OVERLAY_DEFAULT_LOAD_INTERVAL_SECONDS)

        self.images_dict = {
            'a' : {
                'data'     : None,
                'url'      : self.config.get('IMAGE_OVERLAY', {}).get('A_URL', ''),
                'image_file_type' : self.config.get('IMAGE_OVERLAY', {}).get('A_IMAGE_FILE_TYPE', IMAGE_OVERLAY_DEFAULT_FILE_TYPE),
                'username' : self.config.get('IMAGE_OVERLAY', {}).get('A_USERNAME', ''),
                'password' : self.config.get('IMAGE_OVERLAY', {}).get('A_PASSWORD', ''),
                'width'    : self.config.get('IMAGE_OVERLAY', {}).get('A_WIDTH', IMAGE_OVERLAY_DEFAULT_DIMENSION_PX),
                'height'   : self.config.get('IMAGE_OVERLAY', {}).get('A_HEIGHT', IMAGE_OVERLAY_DEFAULT_DIMENSION_PX),
                'x'        : self.config.get('IMAGE_OVERLAY', {}).get('A_X', IMAGE_OVERLAY_DEFAULT_X_OFFSET_PX),
                'y'        : self.config.get('IMAGE_OVERLAY', {}).get('A_Y', IMAGE_OVERLAY_DEFAULT_Y_OFFSET_PX),
            },
        }


        self._timeout = self.REQUEST_TIMEOUT_SECONDS
        self.last_bounds = None


    def apply(self, image_data):
        """Composite cached overlays in place and record the final image bounds."""
        self.last_bounds = None
        cache_key = self._cache_key()
        now_time = time.time()
        worker_to_start = False
        with _IMAGE_OVERLAY_CACHE_LOCK:
            cached = _IMAGE_OVERLAY_CACHE.get(cache_key)
            if cached:
                self.images_dict['a']['data'] = cached[0]
                cache_age = now_time - cached[1]
                _IMAGE_OVERLAY_CACHE.move_to_end(cache_key)
            else:
                cache_age = self.load_interval

            retry_after = _IMAGE_OVERLAY_RETRY_AFTER.get(cache_key, 0)
            if (cache_age >= self.load_interval and now_time >= retry_after
                    and cache_key not in _IMAGE_OVERLAY_WORKERS):
                _IMAGE_OVERLAY_WORKERS.add(cache_key)
                worker_to_start = True

        if worker_to_start:
            previous_data = self.images_dict['a']['data']
            try:
                future = _IMAGE_OVERLAY_EXECUTOR.submit(self.load_image)
            except Exception:
                logger.exception('Unable to schedule image overlay background refresh')
                with _IMAGE_OVERLAY_CACHE_LOCK:
                    _IMAGE_OVERLAY_WORKERS.discard(cache_key)
                    _IMAGE_OVERLAY_RETRY_AFTER[cache_key] = (
                        time.time() + _IMAGE_OVERLAY_RETRY_COOLDOWN_SECONDS
                    )
                    while len(_IMAGE_OVERLAY_RETRY_AFTER) > _IMAGE_OVERLAY_CACHE_MAX_ENTRIES:
                        _IMAGE_OVERLAY_RETRY_AFTER.pop(next(iter(_IMAGE_OVERLAY_RETRY_AFTER)))
            else:
                future.add_done_callback(
                    lambda completed: self._cache_loaded_image(cache_key, previous_data, completed, self)
                )


        image_height, image_width = image_data.shape[:2]

        for image_dict in self.images_dict.values():
            if isinstance(image_dict['data'], type(None)):
                logger.warning('No image data for image overlay')
                return


            overlay_height, overlay_width = image_dict['data'].shape[:2]

            # Negative coordinates are measured from the far image edge. Clip
            # any remaining overflow at the source and destination boundaries.
            x = image_width + image_dict['x'] if image_dict['x'] < 0 else image_dict['x']
            y = image_height + image_dict['y'] if image_dict['y'] < 0 else image_dict['y']

            if overlay_width <= image_width and x + overlay_width > image_width:
                x = image_width - overlay_width
            elif overlay_width > image_width:
                x = 0

            if overlay_height <= image_height and y + overlay_height > image_height:
                y = image_height - overlay_height
            elif overlay_height > image_height:
                y = 0

            source_x = max(0, -x)
            source_y = max(0, -y)
            destination_x = max(0, x)
            destination_y = max(0, y)
            visible_width = min(overlay_width - source_x, image_width - destination_x)
            visible_height = min(overlay_height - source_y, image_height - destination_y)

            if visible_width <= 0 or visible_height <= 0:
                continue

            # Bounds describe only pixels that are actually composited.
            self.last_bounds = (destination_x, destination_y, visible_width, visible_height)
            overlay_crop = image_dict['data'][
                source_y:source_y + visible_height,
                source_x:source_x + visible_width,
            ]
            image_crop = image_data[
                destination_y:destination_y + visible_height,
                destination_x:destination_x + visible_width,
            ]

            if overlay_crop.shape[2] == 4:
                # data is PNG with alpha mask
                import numpy

                overlay_bgr = overlay_crop[:, :, :3]
                overlay_alpha = (overlay_crop[:, :, 3] / 255).astype(numpy.float32)
                alpha_mask = numpy.dstack((overlay_alpha, overlay_alpha, overlay_alpha))
                image_crop = (image_crop * (1 - alpha_mask) + overlay_bgr * alpha_mask).astype(numpy.uint8)
                image_data[
                    destination_y:destination_y + visible_height,
                    destination_x:destination_x + visible_width,
                ] = image_crop
            else:
                # Replace the destination region when the source has no alpha channel.
                image_data[
                    destination_y:destination_y + visible_height,
                    destination_x:destination_x + visible_width,
                ] = overlay_crop


    def _cache_key(self):
        """Return a stable key for the remote asset and its decode settings."""
        image_config = self.config.get('IMAGE_OVERLAY', {})
        transfer_config = self.config.get('FILETRANSFER', {})
        key_data = {
            'url': image_config.get('A_URL', ''),
            'type': image_config.get('A_IMAGE_FILE_TYPE', IMAGE_OVERLAY_DEFAULT_FILE_TYPE),
            'username': image_config.get('A_USERNAME', ''),
            'password': image_config.get('A_PASSWORD', ''),
            'width': image_config.get('A_WIDTH', IMAGE_OVERLAY_DEFAULT_DIMENSION_PX),
            'height': image_config.get('A_HEIGHT', IMAGE_OVERLAY_DEFAULT_DIMENSION_PX),
            'force_ipv4': transfer_config.get('FORCE_IPV4', False),
            'force_ipv6': transfer_config.get('FORCE_IPV6', False),
            'curl_options': transfer_config.get('LIBCURL_OPTIONS', {}),
        }
        encoded = json.dumps(key_data, sort_keys=True, default=str).encode('utf-8')
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _cache_loaded_image(cache_key, previous_data, future, overlay_instance):
        """Publish a completed refresh and release its worker slot atomically."""
        try:
            future.result()
            image_data = overlay_instance.images_dict['a']['data']
        except Exception:
            logger.exception('Image overlay background refresh failed')
            image_data = None

        with _IMAGE_OVERLAY_CACHE_LOCK:
            try:
                if image_data is None or image_data is previous_data:
                    _IMAGE_OVERLAY_RETRY_AFTER[cache_key] = (
                        time.time() + _IMAGE_OVERLAY_RETRY_COOLDOWN_SECONDS
                    )
                    while len(_IMAGE_OVERLAY_RETRY_AFTER) > _IMAGE_OVERLAY_CACHE_MAX_ENTRIES:
                        _IMAGE_OVERLAY_RETRY_AFTER.pop(next(iter(_IMAGE_OVERLAY_RETRY_AFTER)))
                else:
                    _IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)
                    _IMAGE_OVERLAY_CACHE[cache_key] = (image_data, time.time())
                    _IMAGE_OVERLAY_CACHE.move_to_end(cache_key)
                    while len(_IMAGE_OVERLAY_CACHE) > _IMAGE_OVERLAY_CACHE_MAX_ENTRIES:
                        _IMAGE_OVERLAY_CACHE.popitem(last=False)
            finally:
                # Keep the key active until the cache or retry state is visible.
                _IMAGE_OVERLAY_WORKERS.discard(cache_key)

    @staticmethod
    def _is_supported_url(url):
        """Accept HTTP(S) URLs and local file URLs configured by an administrator."""
        try:
            parsed_url = urlsplit(str(url or '').strip())
        except ValueError:
            return False

        scheme = parsed_url.scheme.lower()
        if scheme in ('http', 'https'):
            return bool(parsed_url.hostname)
        if scheme == 'file':
            return parsed_url.netloc in ('', 'localhost') and parsed_url.path.startswith('/')
        return False

    def load_image(self):
        """Fetch an administrator-configured HTTP(S) or local-file overlay outside capture.

        Private and loopback destinations are intentionally allowed for trusted
        observatory LAN sources. Only administrators can save these URLs through
        the configuration view, so this is an administrator trust boundary,
        not a general-purpose URL fetch endpoint. Redirects remain HTTP(S), and
        connection, total-time and response-size limits apply to each download.
        """
        import pycurl

        for image_dict in self.images_dict.values():
            url = str(image_dict['url'] or '').strip()
            if not self._is_supported_url(url):
                logger.error('Image overlay URL must use HTTP, HTTPS, or a local file URL')
                return
            parsed_url = urlsplit(url)

            client = pycurl.Curl()

            client.setopt(pycurl.CONNECTTIMEOUT, int(self._timeout))

            client.setopt(pycurl.HTTPHEADER, ['Accept: */*', 'Connection: Close'])

            client.setopt(pycurl.FOLLOWLOCATION, 1)

            client.setopt(pycurl.SSL_VERIFYPEER, False)  # disable certificate verification
            client.setopt(pycurl.SSL_VERIFYHOST, False)  # disable hostname verification


            # Inherit settings from filetransfer section
            if self.config['FILETRANSFER'].get('FORCE_IPV4'):
                client.setopt(pycurl.IPRESOLVE, pycurl.IPRESOLVE_V4)
            elif self.config['FILETRANSFER'].get('FORCE_IPV6'):
                client.setopt(pycurl.IPRESOLVE, pycurl.IPRESOLVE_V6)


            # Apply custom options from config
            libcurl_opts = self.config['FILETRANSFER'].get('LIBCURL_OPTIONS', {})
            for k, v in libcurl_opts.items():
                # Not catching any exceptions here
                # Options are validated in web config

                if k.startswith('#'):
                    continue

                if k.startswith('CURLOPT_'):
                    k = k[8:]

                curlopt = getattr(pycurl, k)
                client.setopt(curlopt, v)

            # Apply this after custom options so redirects cannot switch to
            # local-file or other non-HTTP protocols.
            allowed_protocols = pycurl.PROTO_HTTP | pycurl.PROTO_HTTPS | pycurl.PROTO_FILE
            client.setopt(pycurl.PROTOCOLS, allowed_protocols)
            if hasattr(pycurl, 'REDIR_PROTOCOLS'):
                client.setopt(pycurl.REDIR_PROTOCOLS, pycurl.PROTO_HTTP | pycurl.PROTO_HTTPS)
            client.setopt(pycurl.CONNECTTIMEOUT, int(self._timeout))
            client.setopt(pycurl.TIMEOUT, int(self._timeout))

            if image_dict['username']:
                client.setopt(pycurl.USERPWD, '{0:s}:{1:s}'.format(image_dict['username'], image_dict['password']))
                client.setopt(pycurl.HTTPAUTH, pycurl.HTTPAUTH_ANY)


            logger.info('Image Overlay URL: %s', image_dict['url'])

            client.setopt(pycurl.URL, image_dict['url'])


            f_image = io.BytesIO()

            def write_image_chunk(chunk):
                if f_image.tell() + len(chunk) > self.MAX_DOWNLOAD_BYTES:
                    raise ValueError('Image overlay download exceeds size limit')
                return f_image.write(chunk)

            client.setopt(pycurl.WRITEFUNCTION, write_image_chunk)


            try:
                client.perform()
            except pycurl.error as e:
                rc, msg = e.args

                if rc in [pycurl.E_LOGIN_DENIED]:
                    logger.error('Authentication failed')
                elif rc in [pycurl.E_COULDNT_RESOLVE_HOST]:
                    logger.error('Hostname resolution failed')
                elif rc in [pycurl.E_COULDNT_CONNECT]:
                    logger.error('Connection failed')
                elif rc in [pycurl.E_OPERATION_TIMEDOUT]:
                    logger.error('Connection timed out')
                elif rc in [pycurl.E_URL_MALFORMAT]:
                    logger.error('Malformed URL')
                elif rc in [pycurl.E_UNSUPPORTED_PROTOCOL]:
                    logger.error('Unsupported protocol')
                else:
                    logger.error('pycurl error code: %d', rc)

                client.close()

                f_image.close()
                return


            http_error = client.getinfo(pycurl.RESPONSE_CODE)
            if http_error >= 400:
                logger.error('HTTP return code: %d', http_error)
                client.close()
                f_image.close()
                return


            client.close()


            f_image.seek(0)  # rewind file
            if image_dict['image_file_type'] == IMAGE_OVERLAY_JPEG_FILE_TYPE:
                import simplejpeg

                try:
                    image_data = simplejpeg.decode_jpeg(f_image.read(), colorspace='BGR')
                except ValueError as e:
                    logger.error('Failed to decode image file: %s', str(e))
                    f_image.close()
                    return
            else:
                import numpy

                # use opencv for everything else
                image_numpy = numpy.asarray(bytearray(f_image.read()), dtype=numpy.uint8)
                image_data = cv2.imdecode(image_numpy, cv2.IMREAD_UNCHANGED)

                if isinstance(image_data, type(None)):
                    logger.error('Failed to decode image file')
                    f_image.close()
                    return


            f_image.close()


            # we want to set a specific size instead of scaling to
            # ensure an image suddenly does not change sizes in the overlay
            image_data = cv2.resize(image_data, (image_dict['width'], image_dict['height']), interpolation=cv2.INTER_AREA)


            # update the image data
            image_dict['data'] = image_data

