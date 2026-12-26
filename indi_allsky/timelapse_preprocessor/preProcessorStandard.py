from pathlib import Path
import tempfile
import logging

import cv2
import numpy
from PIL import Image

from .preProcessorBase import PreProcessorBase
from ..exceptions import TimelapseException


logger = logging.getLogger('indi_allsky')


class PreProcessorStandard(PreProcessorBase):

    def __init__(self, *args, **kwargs):
        super(PreProcessorStandard, self).__init__(*args, **kwargs)


        # this needs to be a class variable
        # tmp folder needs to be in /tmp so symlinks are supported (image_dir might be fat32)
        self.temp_seqfolder = tempfile.TemporaryDirectory(suffix='_timelapse')  # context manager automatically deletes files when finished
        self._seqfolder = Path(self.temp_seqfolder.name)

        self.temp_convertfolder = None  # only needed if there are images to convert


    def main(self, file_list):
        # IMAGE_FILE_TYPE might have been different when the images were saved
        file_types = set('jpg' if f.suffix in ('.jpg', '.jpeg') else f.suffix[1:] for f in file_list)

        if len(file_types) == 1:
            self._image_file_type = file_types.pop()
        elif file_types:
            # ffmpeg uses the same decoder for the whole sequence and drops the images it cannot decode
            logger.warning('Timelapse has multiple image types (%s), converting to jpg', ', '.join(sorted(file_types)))
            self._image_file_type = 'jpg'


        for i, f in enumerate(file_list):
            if self.image_file_type == 'jpg' and f.suffix not in ('.jpg', '.jpeg'):
                f = self.convert(i, f)

            # the symlink files must start at index 0 or ffmpeg will fail
            p_symlink = self.seqfolder.joinpath('{0:05d}.{1:s}'.format(i, self.image_file_type))
            p_symlink.symlink_to(f)


    def convert(self, i, f):
        if isinstance(self.temp_convertfolder, type(None)):
            # setup a folder for scratch files which can be deleted if orphaned
            scratch_base_dir = self.image_dir.joinpath('scratch')
            if not scratch_base_dir.exists():
                scratch_base_dir.mkdir(parents=True)

            # /tmp might be too small for full size images
            self.temp_convertfolder = tempfile.TemporaryDirectory(dir=scratch_base_dir, suffix='_timelapse')


        image = cv2.imread(str(f), cv2.IMREAD_COLOR)

        if isinstance(image, type(None)):
            # ffmpeg will skip the image, the index of the other images must not change
            logger.error('Unable to read %s', f)
            return f


        outfile_p = Path(self.temp_convertfolder.name).joinpath('{0:05d}.jpg'.format(i))
        if not cv2.imwrite(str(outfile_p), image, [cv2.IMWRITE_JPEG_QUALITY, self.config['IMAGE_FILE_COMPRESSION']['jpg']]):
            # ffmpeg would end the video at the missing image
            raise TimelapseException('Failed to write {0:s}'.format(str(outfile_p)))

        return outfile_p


    def encoded_frames(self, paths, suffix):
        """Stream reprojected frames without creating another copy of the night."""
        for path in paths:
            if path not in self.frame_alignments and path.suffix.lower() == suffix:
                yield path.read_bytes()
                continue
            try:
                with Image.open(path) as frame:
                    image = cv2.cvtColor(numpy.asarray(frame.convert('RGB')), cv2.COLOR_RGB2BGR)
            except (OSError, ValueError, cv2.error) as exc:
                raise TimelapseException('Could not decode timelapse frame: %s' % path) from exc
            try:
                image = self.aligned_image(path, image)
                ok, encoded = cv2.imencode(suffix, image)
            except cv2.error as exc:
                raise TimelapseException('Could not reproject timelapse frame: %s' % path) from exc
            if not ok:
                raise TimelapseException('Could not encode oriented timelapse frame: %s' % path)
            yield memoryview(encoded)
