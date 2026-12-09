"""Current application schema, built from the immutable initial revision."""

from .migrations.v1_schema import *


DEFAULT_SETTINGS = {
    'reference_version': '0', 'threshold': '0.5', 'margin': '0.1', 'phash_distance': '4',
    'aspect_tolerance': '0.01', 'ssim_threshold': '0.98', 'site_title': 'Gallery Faces',
    'agent_review_rules': '', 'detection_threshold': '0.5', 'face_game_threshold': '0.3',
    **{f'og_{field}{locale}': '' for field in ('title', 'description', 'image', 'url') for locale in ('', '_ja')},
}
