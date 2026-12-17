"""MiniMax-M2.5 量化 16 层纯 prefill 设备时间候选模型（含批内最长前缀）（ms），910B3，TP=2。

训练使用最初 29 个工况与后续 96 个受控工况的正式测量均值。
每个工况等权，最小化相对误差平方和。60 个 Synthetic 批次留作验证。
输入为同一次 forward 内各请求的 [已有上下文 token 数, 本步新增 token 数]。
可导入 estimate_batch_ms，或运行本文件并传入 JSON 列表。
"""

import argparse
import json


def estimate_batch_ms(shapes):
    """返回非空批次的 16 层计算时间，单位毫秒。"""
    total_tokens = 0
    attention_work = 0.0
    max_history = 0
    for history, new_tokens in shapes:
        if type(history) is not int or type(new_tokens) is not int:
            raise ValueError("H and U must be integer token counts")
        if history < 0 or new_tokens < 1:
            raise ValueError("prefill requires H >= 0 and U >= 1")
        max_history = max(max_history, history)
        total_tokens += new_tokens
        attention_work += new_tokens * (history + new_tokens / 2)
    if not total_tokens:
        raise ValueError("expected a nonempty prefill batch")
    return max(
        56.47612769789528,
        23.505957190740318
        + 26.198432763472642 * (total_tokens / 1024)
        + 1.511000004764675 * (attention_work / 1_000_000)
        + 8.02353208526295 * (max_history / 65536),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("shapes", help="JSON list of [H, U] pairs")
    args = parser.parse_args()
    try:
        print(f"{estimate_batch_ms(json.loads(args.shapes)):.6f}")
    except (TypeError, ValueError) as error:
        parser.error(str(error))
