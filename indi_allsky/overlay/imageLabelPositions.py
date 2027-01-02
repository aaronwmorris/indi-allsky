"""Shared image-label position presets and directive identifiers.

Keep the renderer, Config template, and browser controls on the same identifiers.
Presets describe recommended anchor locations. Free #position coordinates use
integers from 0 to 1000, normalized across the available label-placement area:
the production image dimensions minus the rendered label-block dimensions.
The renderer converts these normalized values to source-image pixels, while the
browser scales the production measurements to the displayed preview. Legacy
#xy and #anchor directives retain their separate renderer-defined semantics.
"""

IMAGE_LABEL_POSITION_CHOICES = (
    ('top-left', 'Top left', '-135deg'),
    ('top-center', 'Top centre', '-90deg'),
    ('top-right', 'Top right', '-45deg'),
    ('middle-left', 'Middle left', '180deg'),
    ('middle-center', 'Centre', None),
    ('middle-right', 'Middle right', '0deg'),
    ('bottom-left', 'Bottom left', '135deg'),
    ('bottom-center', 'Bottom centre', '90deg'),
    ('bottom-right', 'Bottom right', '45deg'),
)
IMAGE_LABEL_POSITIONS = tuple(choice[0] for choice in IMAGE_LABEL_POSITION_CHOICES)
IMAGE_LABEL_DEFAULT_POSITION = 'bottom-left'
IMAGE_LABEL_DEFAULT_POSITION_LABEL = next(
    label for position, label, _rotation in IMAGE_LABEL_POSITION_CHOICES
    if position == IMAGE_LABEL_DEFAULT_POSITION
)
IMAGE_LABEL_POSITION_GRID_DIVISIONS = 3
IMAGE_LABEL_POSITION_PATTERN = '|'.join(IMAGE_LABEL_POSITIONS)

IMAGE_LABEL_MIN_MARGIN_PX = 12
IMAGE_LABEL_MARGIN_RATIO = 0.02
IMAGE_LABEL_POSITION_DIRECTIVE = 'position'
IMAGE_LABEL_LEGACY_DIRECTIVE_PATTERN = r'(?:xy\s*:\s*-?\d+\s*,\s*-?\d+|anchor\s*:\s*[a-z]{2})(?:\s+.*)?'
