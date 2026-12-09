from typing import Literal


Subtype = Literal['post', 'account', 'list', 'monitor_scheduled', 'monitor_now', 'monitor_initial',
                  'monitor_backfill', 'monitor', 'auto', 'highres', 'unknown', 'all_faces', 'import', 'restore', 'avatar', 'trash_restore', 'cache_restore']
Tier = Literal['avatar', 'single', 'scheduled', 'bulk', 'maintenance']
TIERS = ('avatar', 'single', 'scheduled', 'bulk', 'maintenance')
NEXT_RANK = "(SELECT coalesce(max(queue_rank_at),0)+1 FROM tasks WHERE status IN ('queued','running'))"
COMPUTE = "kind IN ('detect','rematch')"


def priority(column):
    return 'CASE ' + column + ' ' + ' '.join(f"WHEN '{tier}' THEN {rank}" for rank, tier in enumerate(TIERS)) + ' END'
