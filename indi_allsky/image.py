        #logger.info('Image filename: %s', filename)

        if filename.exists():
            logger.error('File exists: %s (skipping)', filename)
            return latest_file, None


        # Stage the archive in its destination directory for a same-filesystem atomic rename.
        # Stream from latest_file so large captures do not need to be held in memory.
        archive_tmp = tempfile.NamedTemporaryFile(
            mode='w+b', delete=False, dir=str(folder),
            prefix='.tmp-', suffix='.{0}'.format(self.config['IMAGE_FILE_TYPE']),
        )
        archive_tmp_path = Path(archive_tmp.name)
        try:
            with archive_tmp, latest_file.open('rb') as source_file:
                source_size = os.fstat(source_file.fileno()).st_size
                if not source_size:
                    raise OSError('Cannot archive an empty latest image')
                shutil.copyfileobj(source_file, archive_tmp)
                # Persist the complete staged archive before publishing its final name.
                archive_tmp.flush()
                os.fsync(archive_tmp.fileno())
                if archive_tmp.tell() != source_size:
                    raise OSError('Incomplete archive image copy')

            # A hard link publishes the complete file atomically without replacing
            # an archive another writer may have created since the earlier exists check.
            archive_tmp_path.chmod(0o644)
            try:
                os.link(str(archive_tmp_path), str(filename))
            except FileExistsError:
                logger.error('File exists: %s (skipping)', filename)
                return latest_file, None
        finally:
            # The final name retains the completed file; remove the staging name.
            archive_tmp_path.unlink(missing_ok=True)

        return latest_file, filename


    def write_status_json(self, i_ref, adu, adu_average):
        status = {
            'name'                : 'indi_json',
            'camera_uuid'         : i_ref.camera_uuid,
            'class'               : 'ccd',
            'device'              : i_ref.camera_name,
            'night'               : self.night_av[constants.NIGHT_NIGHT],
            'temp'                : self.sensors_temp_av[constants.SENSOR_TEMP_CCD_TEMP],
            'gain'                : i_ref.gain,
            'exposure'            : i_ref.exposure,
            'stable_exposure'     : int(self.exposure_o.target_adu_found),
            'target_adu'          : i_ref.target_adu,
            'current_adu_target'  : self.exposure_o.current_adu_target,