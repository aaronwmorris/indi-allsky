import math
from pathlib import Path
import numpy
import cv2
from .overlay_constants import (
    MOON_OVERLAY_DEFAULT_X, MOON_OVERLAY_DEFAULT_Y,
    MOON_OVERLAY_DEFAULT_SCALE, MOON_OVERLAY_DEFAULT_DARK_SIDE_SCALE,
)


class IndiAllSkyMoonOverlay(object):
    """Render the Moon phase graphic and track its final image-space bounds."""

    full = (255, 255, 255)
    dark = (None, None, None)  # set later

    left_start = 180
    left_end = 360
    right_start = 0
    right_end = 180

    def __init__(self, config):
        self.config = config

        self.moon_file = Path(__file__).parent.parent.joinpath(
            'flask', 'static', 'astropanel', 'img', 'moon_rot.png'
        )
        self.moon_orig = None
        self.last_bounds = None

        self.scale = self.config.get('MOON_OVERLAY', {}).get('SCALE', MOON_OVERLAY_DEFAULT_SCALE)

        self.x = self.config.get('MOON_OVERLAY', {}).get('X', MOON_OVERLAY_DEFAULT_X)
        self.y = self.config.get('MOON_OVERLAY', {}).get('Y', MOON_OVERLAY_DEFAULT_Y)

        self.flip_v = self.config.get('MOON_OVERLAY', {}).get('FLIP_V')
        self.flip_h = self.config.get('MOON_OVERLAY', {}).get('FLIP_H')

        self.dark_side_scale = self.config.get('MOON_OVERLAY', {}).get('DARK_SIDE_SCALE', MOON_OVERLAY_DEFAULT_DARK_SIDE_SCALE)
        dark_ratio = int(self.dark_side_scale * 255)
        self.dark = (dark_ratio, dark_ratio, dark_ratio)

    def apply(self, image_data, moon_cycle_percent, moon_phase):
        """Composite the requested lunar phase into image_data in place.

        Negative configured offsets are measured back from the corresponding
        image edge; the final graphic is clamped and cropped to the image.
        """
        self.last_bounds = None
        if self.moon_orig is None:
            # moon data not loaded until it is needed
            self.moon_orig = cv2.imread(str(self.moon_file), cv2.IMREAD_UNCHANGED)

        moon = self.moon_orig.copy()

        moon_height, moon_width = moon.shape[:2]
        moon_radius = int((moon_width / 2) - 15)  # horizontal radius of the moon

        moon_area = math.pi * (moon_radius ** 2)

        if moon_cycle_percent <= 25:
            start_scale = self.full
            half_start = self.left_start
            half_end = self.left_end
            half_scale = self.dark
            crescent_scale = self.dark

            ellipse_area = (moon_area * ((1 - (moon_phase / 100)) - 0.5)) * 2
            ellipse_b = abs(int(ellipse_area / (math.pi * moon_radius)))
        elif moon_cycle_percent <= 50:
            start_scale = self.dark
            half_start = self.right_start
            half_end = self.right_end
            half_scale = self.full
            crescent_scale = self.full

            ellipse_area = (moon_area * ((moon_phase / 100) - 0.5)) * 2
            ellipse_b = abs(int(ellipse_area / (math.pi * moon_radius)))
        elif moon_cycle_percent <= 75:
            start_scale = self.dark
            half_start = self.left_start
            half_end = self.left_end
            half_scale = self.full
            crescent_scale = self.full

            ellipse_area = (moon_area * ((moon_phase / 100) - 0.5)) * 2
            ellipse_b = abs(int(ellipse_area / (math.pi * moon_radius)))
        else:
            start_scale = self.full
            half_start = self.right_start
            half_end = self.right_end
            half_scale = self.dark
            crescent_scale = self.dark

            ellipse_area = (moon_area * ((1 - (moon_phase / 100)) - 0.5)) * 2
            ellipse_b = abs(int(ellipse_area / (math.pi * moon_radius)))

        mask = numpy.zeros([moon_height, moon_width, 3], dtype=numpy.uint8)
        mask = cv2.circle(
            img=mask,
            center=(int(moon_height / 2), int(moon_width / 2)),
            radius=moon_radius,
            color=start_scale,
            thickness=cv2.FILLED,
        )

        # Cover half the moon
        mask = cv2.ellipse(
            img=mask,
            center=(int(moon_height / 2), int(moon_width / 2)),
            axes=(moon_radius, moon_radius),
            angle=270,
            startAngle=half_start,
            endAngle=half_end,
            color=half_scale,
            thickness=cv2.FILLED,
        )

        # Draw the crescent
        mask = cv2.ellipse(
            img=mask,
            center=(int(moon_height / 2), int(moon_width / 2)),
            axes=(moon_radius, ellipse_b),
            angle=270,
            startAngle=0,
            endAngle=360,
            color=crescent_scale,
            thickness=cv2.FILLED,
        )

        mask = (mask / 255).astype(numpy.float32)

        moon_bgr = moon[:, :, :3]
        moon_alpha = moon[:, :, 3]

        moon = (moon_bgr * mask).astype(numpy.uint8)

        moon = numpy.dstack((moon, moon_alpha))

        # Resize the moon to the configured overlay scale.
        new_moon_width = int(moon_width * self.scale)
        new_moon_height = int(moon_height * self.scale)
        moon = cv2.resize(moon, (new_moon_width, new_moon_height), interpolation=cv2.INTER_AREA)

        if self.flip_v:
            moon = cv2.flip(moon, 0)

        if self.flip_h:
            moon = cv2.flip(moon, 1)

        image_height, image_width = image_data.shape[:2]
        if image_width < new_moon_width or image_height < new_moon_height:
            return

        # Resolve negative offsets relative to the image's right and bottom edges.
        if self.x < 0:
            x = image_width + self.x
        else:
            x = self.x

        if self.y < 0:
            y = image_height + self.y
        else:
            y = self.y

        # Keep the complete moon inside the image.
        if x > image_width - new_moon_width:
            x = image_width - new_moon_width

        if y > image_height - new_moon_height:
            y = image_height - new_moon_height

        if x < 0:
            x = 0
        if y < 0:
            y = 0

        # Select the image region covered by the moon.
        image_crop = image_data[
            y:y + new_moon_height,
            x:x + new_moon_width,
        ]

        moon_bgr = moon[:, :, :3]
        moon_alpha = (moon[:, :, 3] / 255).astype(numpy.float32)

        # Expand the alpha channel to match the three image colour channels.
        alpha_mask = numpy.dstack((
            moon_alpha,
            moon_alpha,
            moon_alpha,
        ))

        # Blend the moon with the image using its transparency.
        image_crop = (image_crop * (1 - alpha_mask) + moon_bgr * alpha_mask).astype(numpy.uint8)

        # Write the blended region back into the original image.
        image_data[
            y:y + new_moon_height,
            x:x + new_moon_width,
        ] = image_crop
        self.last_bounds = (int(x), int(y), int(new_moon_width), int(new_moon_height))

