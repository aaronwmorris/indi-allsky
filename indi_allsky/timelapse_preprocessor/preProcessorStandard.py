from pathlib import Path
import tempfile
import logging

from PIL import Image

from .preProcessorBase import PreProcessorBase


logger = logging.getLogger('indi_allsky')


class PreProcessorStandard(PreProcessorBase):

    # extensions which are the same image format
    extension_aliases = {
        'jpeg' : 'jpg',
        'tiff' : 'tif',
    }


    def __init__(self, *args, **kwargs):
        super(PreProcessorStandard, self).__init__(*args, **kwargs)


        # this needs to be a class variable
        # tmp folder needs to be in /tmp so symlinks are supported (image_dir might be fat32)
        self.temp_seqfolder = tempfile.TemporaryDirectory(suffix='_timelapse')  # context manager automatically deletes files when finished
        self._seqfolder = Path(self.temp_seqfolder.name)

        self.temp_convertfolder = None  # only created if images have to be converted


    def main(self, file_list):
        image_format = self.getFormat(self.config['IMAGE_FILE_TYPE'])

        image_count = 0
        convert_count = 0

        for f in file_list:
            f_source = Path(f)

            if self.getFormat(f_source.suffix.lstrip('.')) != image_format:
                # ffmpeg decodes the whole sequence with a single codec, images in
                # another format have to be converted or they are missing in the video
                f_source = self.convert(f_source, image_count)

                if isinstance(f_source, type(None)):
                    continue

                convert_count += 1


            # the symlink files must start at index 0 and have no gaps or ffmpeg will fail
            p_symlink = self.seqfolder.joinpath('{0:05d}.{1:s}'.format(image_count, self.config['IMAGE_FILE_TYPE']))
            p_symlink.symlink_to(f_source)

            image_count += 1


        if convert_count:
            logger.warning('Converted %d of %d images to %s for timelapse', convert_count, image_count, self.config['IMAGE_FILE_TYPE'])


    def getFormat(self, extension):
        extension = extension.lower()
        return self.extension_aliases.get(extension, extension)


    def convert(self, f, i):
        if isinstance(self.temp_convertfolder, type(None)):
            # /tmp may be too small for a night of converted images
            # setup a folder for scratch files which can be deleted if orphaned
            scratch_base_dir = self.image_dir.joinpath('scratch')
            scratch_base_dir.mkdir(parents=True, exist_ok=True)

            # this needs to be a class variable
            self.temp_convertfolder = tempfile.TemporaryDirectory(dir=scratch_base_dir, suffix='_timelapse_convert')  # context manager automatically deletes files when finished


        try:
            with Image.open(str(f)) as img:
                img_rgb = img.convert('RGB')
        except OSError as e:  # includes PIL.UnidentifiedImageError
            logger.error('Unable to read - %s: %s', str(e), f)
            return


        outfile_p = Path(self.temp_convertfolder.name).joinpath('{0:05d}.{1:s}'.format(i, self.config['IMAGE_FILE_TYPE']))

        if self.config['IMAGE_FILE_TYPE'] in ('jpg', 'jpeg'):
            img_rgb.save(str(outfile_p), quality=self.config['IMAGE_FILE_COMPRESSION']['jpg'])
        elif self.config['IMAGE_FILE_TYPE'] in ('png',):
            img_rgb.save(str(outfile_p), compress_level=self.config['IMAGE_FILE_COMPRESSION']['png'])
        elif self.config['IMAGE_FILE_TYPE'] in ('webp',):
            img_rgb.save(str(outfile_p), quality=90, lossless=False)
        elif self.config['IMAGE_FILE_TYPE'] in ('tif', 'tiff'):
            img_rgb.save(str(outfile_p), compression='tiff_lzw')
        else:
            raise Exception('Unknown file type: %s', self.config['IMAGE_FILE_TYPE'])


        return outfile_p

