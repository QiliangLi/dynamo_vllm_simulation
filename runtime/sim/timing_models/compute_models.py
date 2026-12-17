"""分模型计算时间接口；各实现保留原有数学与输出契约。"""
from abc import ABC, abstractmethod
from copy import deepcopy


class ComputeTimeModel(ABC):
    mode = None

    def __init__(self, compute):
        self.compute = deepcopy(compute)

    def estimate_step(self, shapes, decode_tokens=0):
        shapes = list(shapes)
        if decode_tokens < 0:
            raise ValueError('negative decode tokens')
        if any(not isinstance(h,int) or not isinstance(u,int) or h<0 or u<=0 for h,u in shapes):
            raise ValueError('shape requires integer h>=0 and u>0')
        if not shapes and not decode_tokens:
            return dict(mode=self.mode, duration_s=0.0, shapes=[])
        return self._estimate_step(shapes, decode_tokens)

    @abstractmethod
    def _estimate_step(self, shapes, decode_tokens):
        """返回 duration_s、shapes 以及该模型原有的估时明细。"""


class LinearComputeTimeModel(ComputeTimeModel):
    mode = 'linear'

    def _estimate_step(self, shapes, decode_tokens):
        c=self.compute
        duration=(c['step_overhead_s']+sum(u for h,u in shapes)*c['prefill_token_s']
                  +decode_tokens*c['decode_token_s'])
        return dict(mode=self.mode,duration_s=duration,
                    shapes=[list(s) for s in shapes],decode_tokens=decode_tokens)
