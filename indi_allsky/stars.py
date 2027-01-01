import time
from pathlib import Path
import cv2
import numpy
import logging


logger = logging.getLogger('indi_allsky')


class IndiAllSkyStars(object):

    _distanceThreshold = 10
    _matchRows = 256


    def __init__(self, config, mask=None):
        self.config = config

        self._sqm_mask_dict = mask

        self._star_mask_dict = dict()
        for binning in self._sqm_mask_dict.keys():
            self._star_mask_dict[binning] = None


        self._detectionThreshold = self.config.get('DETECT_STARS_THOLD', 0.6)

        if self.config['IMAGE_FOLDER']:
            self.image_dir = Path(self.config['IMAGE_FOLDER']).absolute()
        else:
            self.image_dir = Path(__file__).parent.parent.joinpath('html', 'images').absolute()


        # start with a black image
        star_template = numpy.zeros([15, 15], dtype=numpy.uint8)

        # draw a white circle
        cv2.circle(
            img=star_template,
            center=(7, 7),
            radius=3,
            color=255,  # mono
            thickness=cv2.FILLED,
        )

        # blur circle to simulate a star
        self.star_template = cv2.blur(
            src=star_template,
            ksize=(2, 2),
        )

        self.star_template_w, self.star_template_h = self.star_template.shape[::-1]


    def detectObjects(self, original_data, binning):
        """Find star-like sources within the configured observing region.

        A small blurred template is matched against the masked image. Nearby
        threshold matches are treated as the same source so a single star does
        not produce several detections; optional circles are drawn on the
        original image before the detected positions are returned.
        """
        if isinstance(self._star_mask_dict[binning], type(None)):
            # Generate and cache the star mask when it is missing for this binning.
            self._generateStarMask(original_data, binning)

        sep_start = time.time()


        blobs = list()
        for pt in self._matchTemplate(original_data, self._star_mask_dict[binning]):
            for blob in blobs:
                if (abs(pt[0] - blob[0]) < self._distanceThreshold) and (abs(pt[1] - blob[1]) < self._distanceThreshold):
                    break

            else:
                # if none of the points are under the distance threshold, then add it
                blobs.append(pt)


        sep_elapsed_s = time.time() - sep_start
        logger.info('Detected %d stars in %0.4f s', len(blobs), sep_elapsed_s)

        self._drawCircles(original_data, blobs)

        return blobs


    def _matchTemplate(self, original_data, mask):
        # matchTemplate() needs more than 16 bytes of working memory for every pixel, so
        # only the area inside of the mask is searched and only a few rows at a time
        image_height, image_width = original_data.shape[:2]

        overlap_x = self.star_template_w - 1
        overlap_y = self.star_template_h - 1

        # include matches that are partially outside of the mask
        mask_x, mask_y, mask_w, mask_h = cv2.boundingRect(mask)
        x1 = max(mask_x - overlap_x, 0)
        y1 = max(mask_y - overlap_y, 0)
        x2 = min(mask_x + mask_w + overlap_x, image_width)
        y2 = min(mask_y + mask_h + overlap_y, image_height)


        for y in range(y1, y2 - overlap_y, self._matchRows):
            # rows overlap so stars are not lost between the chunks
            chunk = numpy.s_[y:min(y + self._matchRows + overlap_y, y2), x1:x2]

            grey_img = original_data[chunk]
            if len(grey_img.shape) == 3:
                # assume color
                grey_img = cv2.cvtColor(grey_img, cv2.COLOR_BGR2GRAY)

            grey_img = cv2.bitwise_and(grey_img, grey_img, mask=mask[chunk])

            if grey_img.shape[1] < self.star_template_w:
                # mask is too small to contain a star
                return


            result = cv2.matchTemplate(grey_img, self.star_template, cv2.TM_CCOEFF_NORMED)

            for match_y, match_x in numpy.argwhere(result >= self._detectionThreshold):
                yield match_x + x1, match_y + y


    def _generateStarMask(self, img, binning):
        logger.info('Generating mask based on SQM_ROI')


        if not isinstance(self._sqm_mask_dict[binning], type(None)):
            self._star_mask_dict[binning] = self._sqm_mask_dict[binning]
            return


        image_height, image_width = img.shape[:2]

        # create a black background
        mask = numpy.zeros((image_height, image_width), dtype=numpy.uint8)

        sqm_roi = self.config.get('SQM_ROI', [])

        try:
            x1 = int(sqm_roi[0] / binning)
            y1 = int(sqm_roi[1] / binning)
            x2 = int(sqm_roi[2] / binning)
            y2 = int(sqm_roi[3] / binning)
        except IndexError:
            logger.warning('Using central ROI for star detection')
            sqm_fov_div = self.config.get('SQM_FOV_DIV', 4)
            x1 = int((image_width / 2) - (image_width / sqm_fov_div))
            y1 = int((image_height / 2) - (image_height / sqm_fov_div))
            x2 = int((image_width / 2) + (image_width / sqm_fov_div))
            y2 = int((image_height / 2) + (image_height / sqm_fov_div))

        # The white area is what we keep
        cv2.rectangle(
            img=mask,
            pt1=(x1, y1),
            pt2=(x2, y2),
            color=255,  # mono
            thickness=cv2.FILLED,
        )

        self._star_mask_dict[binning] = mask


    def _drawCircles(self, sep_data, blob_list):
        if not self.config.get('DETECT_DRAW'):
            return

        image_height, image_width = sep_data.shape[:2]

        color_bgr = list(self.config['TEXT_PROPERTIES']['FONT_COLOR'])
        color_bgr.reverse()

        logger.info('Draw circles around objects')
        for blob in blob_list:
            x, y = blob

            center = (
                int(x + (self.star_template_w / 2)) + 1,
                int(y + (self.star_template_h / 2)) + 1,
            )

            cv2.circle(
                img=sep_data,
                center=center,
                radius=6,
                color=tuple(color_bgr),
                #thickness=cv2.FILLED,
                thickness=1,
            )

