"""Small policy helpers for clearing the retained cloudiness MQTT value.

Queueing and publishing remain in the existing upload pipeline; this module
keeps feature-transition and retry decisions independent of those workflows.
"""

CLOUDINESS_CLEAR_RETRY_DELAYS = (5, 15, 30)


def should_queue_cloudiness_clear(previous_config, current_config):
    """Return whether disabling cloudiness requires clearing its retained topic."""
    was_enabled = previous_config.get('TEMP_SENSOR', {}).get('CLOUDINESS_INDEX_ENABLE', False)
    is_enabled = current_config.get('TEMP_SENSOR', {}).get('CLOUDINESS_INDEX_ENABLE', False)
    mqtt_was_enabled = previous_config.get('MQTTPUBLISH', {}).get('ENABLE', False)
    mqtt_is_enabled = current_config.get('MQTTPUBLISH', {}).get('ENABLE', False)
    return was_enabled and not is_enabled and (mqtt_was_enabled or mqtt_is_enabled)


def is_cloudiness_clear_task(task_data):
    """Identify a retained-topic clear task without coupling to upload details."""
    return bool(task_data.get('cloudiness_clear', False))


def metadata_without_cloudiness(metadata):
    """Return a metadata copy that omits cloudiness when the feature is disabled."""
    if not metadata:
        return metadata
    return {key: value for key, value in metadata.items() if key != 'cloudiness_index'}


def cloudiness_clear_retry_delay(retry_count):
    """Return the next bounded retry delay, or None when retries are exhausted."""
    if isinstance(retry_count, bool) or not isinstance(retry_count, int):
        return None
    if retry_count < 0 or retry_count >= len(CLOUDINESS_CLEAR_RETRY_DELAYS):
        return None
    return CLOUDINESS_CLEAR_RETRY_DELAYS[retry_count]
