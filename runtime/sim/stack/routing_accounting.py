"""Native waiting-score configuration. The central injects the A2 score client."""
import math
from tfs_runtime.score_client import ScoreClient


def normalize(config):
    value = dict(enabled=False, waiting_factor=0.1, rpc_timeout_wall_s=2.0)
    value.update(config.get('routing_accounting', {}))
    if type(value['enabled']) is not bool:
        raise ValueError('routing_accounting.enabled must be boolean')
    factor = value['waiting_factor']
    if type(factor) not in (int, float) or not math.isfinite(factor) or not 0 <= factor <= 1:
        raise ValueError('routing_accounting.waiting_factor must be finite in [0,1]')
    timeout = value['rpc_timeout_wall_s']
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('routing score RPC timeout must be finite and positive')
    if value['enabled'] and (config.get('router_mode') != 'kv'
            or config['admission']['placement'] != 'scheduler'
            or config.get('block_size') not in (1, 16, 128) or config.get('enable_prefix_caching', False)):
        raise ValueError('weighted accounting requires kv router, scheduler admission, block size 1/16/128 and prefix caching off')
    config['routing_accounting'] = value
