from io import BytesIO

import pytest
from PIL import Image

from app.draw_crop import best_start, crop_box, dimensions, render


@pytest.mark.parametrize(('size', 'width', 'height', 'crop', 'output'), [
    ((1200, 800), 1600, 1600, (800, 800), (800, 800)),
    ((1200, 800), 240, 180, (1067, 800), (240, 180)),
    ((51, 101), 30, 1, (51, 2), (30, 1)),
    ((100, 200), 160, None, (100, 200), (100, 200)),
    ((100, 200), None, 50, (100, 200), (25, 50)),
    ((100, 1), 1, None, (100, 1), (1, 1)),
])
def test_dimensions(size, width, height, crop, output):
    assert dimensions(size, width, height) == (crop, output)


def test_lower_tier_can_move_subject_for_a_whole_face_but_not_a_sliver():
    selected = [(300, 400, 100)]
    assert best_start(1000, 300, [selected, [], [(530, 590, 60)]]) == 290
    assert best_start(1000, 300, [selected, [], [(599, 649, 50)]]) == 250
    assert best_start(1000, 300, [[], selected, [(599, 649, 50)]]) == 250


def test_same_tier_compares_count_then_partial_area_then_full_area():
    assert best_start(1000, 100, [[(100, 120, 20), (160, 180, 20), (600, 699, 100)], [], []]) < 120
    assert best_start(1000, 100, [[(100, 180, 40), (220, 240, 10)], [], []]) == 140
    assert best_start(1000, 100, [[(100, 120, 20), (600, 650, 50)], [], []]) == 575


def test_balance_the_tightest_proportional_margins():
    assert best_start(1000, 320, [[(300, 400, 20), (460, 560, 20)], [], []]) == 270
    assert best_start(1000, 210, [[(300, 340, 10), (400, 480, 10)], [], []]) == 290
    assert best_start(1000, 80, [[(2, 42, 20)], [], []]) == 0


def test_ties_center_on_the_face_or_the_image_and_cross_batch_boundaries():
    assert best_start(1000, 100, [[], [(700, 900, 40)], []]) == 750
    assert best_start(1001, 100, [[], [], []]) == 450
    assert best_start(20000, 60, [[], [(9000, 9100, 40)], []]) == 9020


def test_vertical_crop_maps_thumbnail_coordinates_and_ignores_off_image_boxes():
    faces = [([10, 200, 40, 40], 1), ([5, 840, 40, 80], 2), ([0, 0, 0, 0], 2)]
    assert crop_box((50, 250), (50, 50), (200, 1000), faces, [2]) == (0, 190, 50, 240)


def test_exif_orientation_and_noop_or_single_side_skip_face_loading(tmp_path):
    path = tmp_path / 'portrait.jpg'
    image = Image.new('RGB', (90, 30), 'red')
    image.paste('blue', (60, 0, 90, 30))
    exif = Image.Exif()
    exif[274] = 6
    image.save(path, exif=exif)
    def unexpected():
        pytest.fail('face query not needed')
    assert render(path, 100, None, (30, 90), [], unexpected) is None
    data, mime = render(path, None, 45, (30, 90), [], unexpected)
    with Image.open(BytesIO(data)) as resized:
        assert mime == 'image/jpeg' and resized.size == (15, 45)
        assert resized.getexif().get(274, 1) == 1
    data, _ = render(path, 30, 30, (30, 90), [], lambda: [([0, 65, 30, 25], None)])
    with Image.open(BytesIO(data)) as cropped:
        assert cropped.getpixel((15, 15))[2] > 240
