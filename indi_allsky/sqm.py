import math
import cv2
import numpy
import logging

#from . import constants
from .utils import IndiAllSkyExposureUtils


logger = logging.getLogger('indi_allsky')


class IndiAllskySqm(object):

    def __init__(
        self,
        config,
        exposure_av,
        gain_av,
        binning_av,
        mask=None,
    ):
        self.config = config
        self.exposure_av = exposure_av
        self.gain_av = gain_av
        self.binning_av = binning_av

        self._magnitude_offset = self.config.get('CAMERA_SQM', {}).get('MAGNITUDE_OFFSET', 25.0)

        self._expUtils = IndiAllSkyExposureUtils(self.config, self.exposure_av, self.gain_av, self.binning_av)

        # both masks will be combined
        self._external_mask_dict = mask


        self._sqm_mask_dict = dict()
        for x in self._external_mask_dict.keys():
            self._sqm_mask_dict[x] = None


    def averageAdu(self, i_ref):
        """Return the mean image level inside the configured SQM region.

        Mono frames are measured directly; colour frames use the green
        channel. The cached mask limits the measurement to the selected region
        and can also exclude areas covered by an external mask.
        """
        fits_data = i_ref.hdulist[0].data

        #logger.info('Exposure: %0.6f, gain: %0.1f', exposure, gain)


        if len(fits_data.shape) == 2:
            # mono
            sqm_img = fits_data
        else:
            # color
            sqm_img = fits_data[1]  # green channel


        if isinstance(self._sqm_mask_dict[i_ref.binning], type(None)):
            # Generate and cache the SQM mask when it is missing for this binning.
            self._generateSqmMask(sqm_img, i_ref.binning)


        return cv2.mean(src=sqm_img, mask=self._sqm_mask_dict[i_ref.binning])[0]


    def jSqm(self, i_ref):
        ### Janky SQM
        sqm_avg = self.averageAdu(i_ref)

        # offset the sqm based on the exposure and gain
        weighted_sqm_avg = (((self.config['CCD_EXPOSURE_MAX'] - i_ref.exposure) / 10) + 1) * (sqm_avg * (((self._expUtils.GAIN_MAX_NIGHT - i_ref.gain) / 10) + 1))

        logger.info('Raw jSQM: %0.2f, Weighted jSQM: %0.2f', sqm_avg, weighted_sqm_avg)

        return weighted_sqm_avg


    def magnitudeSqm(self, i_ref):
        sqm_avg = self.averageAdu(i_ref)

        try:
            raw_mag = (math.log10(sqm_avg) * 2.5) * -1
        except ValueError as e:
            logger.error('ValueError: %s', str(e))
            raw_mag = 0.0

        mag_sqm = self._magnitude_offset + raw_mag  # raw_mag is negative

        return mag_sqm, raw_mag, sqm_avg


    def _generateSqmMask(self, img, binning):
        logger.info('Generating mask based on SQM_ROI')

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
            logger.warning('Using central ROI for SQM calculations')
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


        # combine masks in case there is overlapping regions
        if not isinstance(self._external_mask_dict[binning], type(None)):
            # combine existing mask with a central ROI
            logger.info('Merging SQM mask with central ROI')
            self._sqm_mask_dict[binning] = cv2.bitwise_and(mask, self._external_mask_dict[binning])
            return


        self._sqm_mask_dict[binning] = mask

