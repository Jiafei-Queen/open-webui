import base64
import io

import pytest
from PIL import Image

from open_webui.utils.images import outbound


def _transparency_case(mode, transparency, transparent_color, opaque_color):
    image = Image.new(mode, (2000, 500), opaque_color)
    for x in range(0, 300):
        for y in range(0, 100):
            image.putpixel((x, y), transparent_color)
    buffer = io.BytesIO()
    image.save(buffer, format='PNG', transparency=transparency)
    return base64.b64encode(buffer.getvalue()).decode('ascii')


@pytest.mark.parametrize('image_format', ['jpeg', 'webp'])
@pytest.mark.parametrize(
    ('mode', 'transparency', 'transparent_color', 'opaque_color'),
    [
        ('RGB', (255, 0, 0), (255, 0, 0), (0, 0, 255)),
        ('L', 0, 0, 255),
    ],
)
def test_trns_png_keeps_transparency_semantics(image_format, mode, transparency, transparent_color, opaque_color):
    data = _transparency_case(mode, transparency, transparent_color, opaque_color)
    settings = outbound.ImageOptimizationSettings(max_side=512, format=image_format, quality=85)

    optimized = outbound._optimize_image('image/png', data, settings)

    assert optimized is not None
    with Image.open(io.BytesIO(base64.b64decode(optimized.data))) as image:
        assert max(image.size) == 512
        if image_format == 'jpeg':
            assert image.mode == 'RGB'
            assert all(channel > 240 for channel in image.getpixel((10, 10)))
        else:
            assert image.mode == 'RGBA'
            assert image.getpixel((10, 10))[3] == 0
