####################################################################################
# Algorithms below were borrowed from PixInsight docs
# https://www.pixinsight.com/doc/legacy/LE/21_noise_reduction/scnr/scnr.html
####################################################################################

#import time
#from pathlib import Path
#import time
import cv2
import numpy
import logging

from . import constants
from .lowmem import apply_lut
from .lowmem import row_chunks


logger = logging.getLogger('indi_allsky')


class IndiAllskyScnr(object):

    def __init__(self, config, night_av):
        self.config = config
        self.night_av = night_av

        self._night = None

        self.amount = self.config.get('SCNR_AMOUNT', 0.50)  # not used by selectable SCNR algorithms

        self._mtf_lut = None


    @property
    def night(self):
        return self._night

    @night.setter
    def night(self, new_night):
        self._night = int(bool(new_night))


    def additive_mask(self, scidata):
        if len(scidata.shape) == 2:
            # grayscale
            return scidata

        #logger.warning('Applying SCNR additive mask')

        data_max = 65535.0 if scidata.dtype == numpy.uint16 else 255.0

        out = scidata.copy()
        for rows in row_chunks(scidata.shape[0]):
            b, g, r = cv2.split(scidata[rows])

            r_norm = r.astype(numpy.float32) / data_max
            b_norm = b.astype(numpy.float32) / data_max
            m = numpy.minimum(1.0, r_norm + b_norm)

            g_float = g.astype(numpy.float32)
            g_new = g_float * (1.0 - self.amount * (1.0 - m))

            out[rows, :, 1] = numpy.clip(g_new, 0, data_max).astype(scidata.dtype)

        return out


    def average_neutral(self, scidata):
        if len(scidata.shape) == 2:
            # grayscale
            return scidata

        #logger.warning('Applying SCNR average neutral')


        #start = time.time()

        out = scidata.copy()
        for rows in row_chunks(scidata.shape[0]):
            b, g, r = cv2.split(scidata[rows])

            # casting to uint16 (for uint8 data) to fix the magenta cast caused by overflows
            m = numpy.add(r.astype(numpy.uint16), b.astype(numpy.uint16)) * 0.5
            out[rows, :, 1] = numpy.minimum(g, m.astype(numpy.uint8))

        #elapsed_s = time.time() - start
        #logger.info('SCNR average neutral in %0.4f s', elapsed_s)

        return out


    def maximum_neutral(self, scidata):
        if len(scidata.shape) == 2:
            # grayscale
            return scidata

        #logger.warning('Applying SCNR maximum neutral')


        b, g, r = cv2.split(scidata)

        #start = time.time()

        m = numpy.maximum(r, b)
        g = numpy.minimum(g, m)

        #elapsed_s = time.time() - start
        #logger.info('SCNR maximum neutral in %0.4f s', elapsed_s)

        return cv2.merge((b, g, r))


    def green_mtf(self, scidata):
        if len(scidata.shape) == 2:
            # grayscale
            return scidata


        #mtf_start = time.time()


        if self.night != self.night_av[constants.NIGHT_NIGHT]:
            self.night = self.night_av[constants.NIGHT_NIGHT]
            self._mtf_lut = None  # recalculate LUT


        if isinstance(self._mtf_lut, type(None)):
            if self.config.get('USE_NIGHT_COLOR', True):
                midtones = self.config.get('SCNR_MTF_MIDTONES', 0.55)
            else:
                if self.night_av[constants.NIGHT_NIGHT]:
                    # night
                    midtones = self.config.get('SCNR_MTF_MIDTONES', 0.55)
                else:
                    # day
                    midtones = self.config.get('SCNR_MTF_MIDTONES_DAY', 0.65)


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

            self._mtf_lut = lut


        b, g, r = cv2.split(scidata)


        mtf_g = apply_lut(g, self._mtf_lut)


        #stretch_elapsed_s = time.time() - mtf_start
        #logger.info('Stretch in %0.4f s', stretch_elapsed_s)

        return cv2.merge((b, mtf_g, r))

