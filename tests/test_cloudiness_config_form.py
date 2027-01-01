import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "indi_allsky" / "flask" / "templates"


def _javascript_array(source, name):
    start = source.index(f"const {name} = [")
    end = source.index("\n];", start)
    return set(re.findall(r"['\"]([^'\"]+)['\"]", source[start:end]))


def test_every_rendered_cloudiness_index_input_is_in_config_save_list():
    sensors_template = (ROOT / "config" / "sensors.html").read_text(encoding="utf-8")
    config_template = (ROOT / "config.html").read_text(encoding="utf-8")

    rendered_fields = set(re.findall(
        r"\{\{\s*form_config\.(TEMP_SENSOR__CLOUDINESS_INDEX_[A-Z0-9_]+)\s*\(",
        sensors_template,
    ))
    submitted_fields = (
        _javascript_array(config_template, "field_names")
        | _javascript_array(config_template, "checkbox_field_names")
    )

    assert rendered_fields
    assert rendered_fields <= submitted_fields, (
        "Cloudiness settings rendered by the Sensors tab are missing from "
        f"the config save lists: {sorted(rendered_fields - submitted_fields)}"
    )
