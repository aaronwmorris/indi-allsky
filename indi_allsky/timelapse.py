import os
import time
from pathlib import Path
import subprocess
import tempfile
import logging
from threading import Thread

from . import timelapse_preprocessor
from .exceptions import TimelapseException


logger = logging.getLogger('indi_allsky')



class TimelapseGenerator(object):

    ### System default
    ffmpeg_bin = 'ffmpeg'

    ### jellyfin-ffmpeg
    #ffmpeg_bin = '/usr/lib/jellyfin-ffmpeg/ffmpeg'


    def __init__(
        self,
        config,
        skip_frames=0,
        pre_processor_class='standard',
    ):
        self.config = config
        self.skip_frames = skip_frames

        self._codec = 'libx264'
        self._framerate = 25
        self._bitrate = '5000k'
        self._vf_scale = ''
        self._video_filter = ''
        self._ffmpeg_extra_options = ''


        pp_class = getattr(timelapse_preprocessor, pre_processor_class)
        self._pre_processor = pp_class(self.config)


    @property
    def codec(self):
        return self._codec

    @codec.setter
    def codec(self, new_codec):
        self._codec = str(new_codec)

    @property
    def framerate(self):
        return self._framerate

    @framerate.setter
    def framerate(self, new_framerate):
        self._framerate = float(new_framerate)

    @property
    def bitrate(self):
        return self._bitrate

    @bitrate.setter
    def bitrate(self, new_bitrate):
        self._bitrate = str(new_bitrate)

    @property
    def vf_scale(self):
        return self._vf_scale

    @vf_scale.setter
    def vf_scale(self, new_vf_scale):
        self._vf_scale = str(new_vf_scale)

    @property
    def video_filter(self):
        return self._video_filter

    @video_filter.setter
    def video_filter(self, new_video_filter):
        self._video_filter = str(new_video_filter)

    @property
    def ffmpeg_extra_options(self):
        return self._ffmpeg_extra_options

    @ffmpeg_extra_options.setter
    def ffmpeg_extra_options(self, new_ffmpeg_extra_options):
        self._ffmpeg_extra_options = str(new_ffmpeg_extra_options)


    @property
    def pre_processor(self):
        return self._pre_processor


    def generate(self, video_file, file_list, preserve_order=False):
        video_file_p = Path(video_file)

        if preserve_order:
            file_list_ordered = list(file_list)
        else:
            # Exclude empty files
            file_list_nonzero = filter(lambda p: p.stat().st_size != 0, file_list)

            # Sort by timestamp
            file_list_ordered = sorted(file_list_nonzero, key=lambda p: p.stat().st_mtime)


        if self.skip_frames:
            logger.warning('Skipping %d frames for timelapse', self.skip_frames)
            file_list_ordered = file_list_ordered[self.skip_frames:]


        source = TimelapseInput(self.pre_processor, file_list_ordered)


        start = time.time()

        cmd = [self.ffmpeg_bin]


        # add codec options
        if self.codec in ['h264_qsv']:
            ### Intel QSV
            cmd.extend(['-init_hw_device', 'qsv=hw', '-filter_hw_device', 'hw'])
        elif self.codec in ['h264_nvenc']:
            ### Nvidia NVENC
            #cmd.extend([])  # nothing to add currently
            pass
        elif self.codec in ['h264_vaapi']:
            ### AMD VAAPI
            #cmd.extend([])  # nothing to add currently
            pass


        cmd.extend([
            '-y',
            '-loglevel', 'level+error',
            '-r', '{0:0.2f}'.format(self.framerate),
            *source.args,
            '-c:v', '{0:s}'.format(self.codec),
            '-b:v', '{0:s}'.format(self.bitrate),
            #'-filter:v', 'setpts=50*PTS',
            '-pix_fmt', 'yuv420p',
            '-movflags', '+faststart',
        ])


        # add video filter if defined
        if self.video_filter:
            logger.warning('Setting FFMPEG video filter: %s', self.video_filter)
            cmd.append('-vf')
            cmd.append(self.video_filter)
        elif self.vf_scale:
            logger.warning('Setting FFMPEG scaling option: %s', self.vf_scale)
            cmd.append('-vf')
            cmd.append('scale={0:s}'.format(self.vf_scale))


        # add extra options
        if self.ffmpeg_extra_options:
            cmd.extend(self.ffmpeg_extra_options.split(' '))


        # finally add filename
        cmd.append('{0:s}'.format(str(video_file_p)))

        logger.info('FFmpeg command: %s', ' '.join(cmd))


        ffmpeg_env = dict()
        if self.config.get('TIMELAPSE', {}).get('FFMPEG_REPORT'):
            home_dir = Path(os.environ['HOME'])
            logger.warning('*** FFMPEG debug report will be generated in %s ***', home_dir)
            ffmpeg_env['FFREPORT'] = 'file={0:s}/ffmpeg-report-%t.log'.format(str(home_dir))


        try:
            output = source.encode(cmd, ffmpeg_env)
            elapsed_s = time.time() - start
            logger.info('Timelapse generated in %0.4f s', elapsed_s)

            for line in output.decode().split('\n'):
                logger.info('ffmpeg: %s', line)
        except (OSError, ValueError, TimelapseException):
            if source.frames is not None:
                video_file_p.unlink(missing_ok=True)
            raise
        except subprocess.CalledProcessError as e:
            elapsed_s = time.time() - start

            logger.info('FFMPEG ran for %0.4f s', elapsed_s)
            logger.error('FFMPEG failed to generate timelapse, return code: %d', e.returncode)

            for line in e.stdout.decode().split('\n'):
                logger.error('ffmpeg: %s', line)

            ### Check if video file was created
            if video_file_p.is_file():
                logger.error('FFMPEG created broken video file, cleaning up')
                video_file_p.unlink()

            raise TimelapseException('FFMPEG return code %d', e.returncode)


        # set default permissions
        video_file_p.chmod(0o644)


class TimelapseInput:
    """Supply FFmpeg with a prepared file sequence or a stream of transformed frames."""

    def __init__(self, processor, paths):
        self.progress = None
        self.frames = None
        self.count = len(paths)
        if getattr(processor, 'frame_alignments', None) and hasattr(processor, 'encoded_frames'):
            suffix = '.jpg' if processor.config['IMAGE_FILE_TYPE'] in ('jpg', 'jpeg') else '.png'
            codec = 'mjpeg' if suffix == '.jpg' else 'png'
            self.args = ['-f', 'image2pipe', '-c:v', codec, '-i', 'pipe:0']
            self.frames = processor.encoded_frames(paths, suffix)
        else:
            prepared = processor.main(paths)
            if prepared is not None:
                self.count = prepared
            self.args = ['-f', 'image2', '-i', str(processor.seqfolder / ('%05d.' + processor.image_file_type))]

    def encode(self, cmd, env):
        # Drain FFmpeg's progress pipe while supplying stdin, keeping diagnostics
        # separate so neither stream can block the other.
        with tempfile.TemporaryFile() as log, subprocess.Popen(
                cmd, env=env, stdin=subprocess.PIPE if self.frames is not None else None,
                stdout=subprocess.PIPE if self.progress else log, stderr=log,
                preexec_fn=lambda: os.nice(19)) as encoder:
            reader = None
            try:
                if self.progress:
                    if self.frames is None:
                        self.progress(encoder.stdout, self.count)
                    else:
                        reader = Thread(target=self.progress, args=(encoder.stdout, self.count))
                        reader.start()
                if self.frames is not None:
                    try:
                        with encoder.stdin:
                            for frame in self.frames:
                                encoder.stdin.write(frame)
                    except BrokenPipeError:
                        pass  # Report the encoder's exit status and diagnostics.
                code = encoder.wait()
            except BaseException:
                encoder.kill()
                encoder.wait()
                raise
            finally:
                if reader is not None:
                    reader.join()
            log.seek(0)
            output = log.read()
            if code:
                raise subprocess.CalledProcessError(code, cmd, output=output)
            return output
