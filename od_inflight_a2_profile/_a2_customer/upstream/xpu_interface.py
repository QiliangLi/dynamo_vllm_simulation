import hashlib
import sys
import os
import zlib
from vllm.config.vllm import VllmConfig
from vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage.common import get_module


import torch
import numpy as np
import xxhash
from vllm.logger import init_logger


logger = init_logger(__name__)

if torch.cuda.is_available():
    try:
        kvs_sdk_path = os.getenv("KVS_SDK_PATH", "/workspace/kvs_lib")
        sys.path.append(kvs_sdk_path)
        import kvs_torch
    except:
        logger.error("xpu interface relies on kvs_torch operator to support cuda!")
elif torch.npu.is_available():
    try:
        rdma_sdk_path = os.getenv("RDMA_SDK_PATH", "/workspace/rdma_lib")
        sys.path.append(rdma_sdk_path)
        import rdma
    except:
        logger.error("xpu interface relies on aiv rdma operator to support npu!")


class XPUStorageInterface:
    # 业务访问KV OD接口
    default_pad_size = 2048

    def __init__(self, device_type, vllm_config: VllmConfig = None):
        self.device_type = device_type
        if self.device_type is None:
            if torch.cuda.is_available():
                self.device_type = "cuda"
            elif torch.npu.is_available():
                self.device_type = "npu"
            else:
                self.device_type = "cpu"
        self._vllm_config = vllm_config
        self.base_addr = []
        self.model_name = vllm_config.model_config.served_model_name
        self.kvnsid = xxhash.xxh32_intdigest(self.model_name, seed=5381)

        logger.warning(f"{self.kvnsid=}")
        self.device_id = 0

        # mla
        self._use_mla = vllm_config.model_config.use_mla

        pass

    def xds_init(self, base_addr: list[int], kv_len: list[int]) -> int:
        """
        同步接口, 调用2层接口
        INPUT:
            model_name: kvs_0/kvs_1，或直接输入自定义模型名称
            base_addr: kvcache多段起始地址list
            kv_len: kvcache多段mem空间size list
        OUTPUT:
            status (1 succeed, 0 failed)
        """
        ret = 0
        if self.device_type == "npu":
            ret = rdma.aiv_init(base_addr, kv_len)
        elif self.device_type == "cuda":
            ret = kvs_torch.kvcache_init(base_addr, kv_len)
            pass
        # CPU has already warned
        return ret
        pass

    def split_uint128(self, num):
        # 提取低 64 位：与 64 个 1 进行按位与操作
        # 0xFFFFFFFFFFFFFFFF 等同于 (1 << 64) - 1
        lower_64 = num & 0xFFFFFFFFFFFFFFFF
        # 提取高 64 位：向右平移 64 位
        upper_64 = num >> 64
        upper_16 = upper_64 & 0xFFFF
        return lower_64, upper_16

    def batch_get_block_key(self, block_hash_list: list[int]) -> list[rdma.BlockKey]:
        if len(block_hash_list) == 0:
            return []
        # fence of passing BlockKey into func
        if isinstance(block_hash_list[0], rdma.BlockKey):
            return block_hash_list
        return [
            rdma.BlockKey(*self.split_uint128(block_hash))
            for block_hash in block_hash_list
        ]

    def batch_split_key_low_high(
        self, block_hash_list: list[int]
    ) -> tuple[list[int], list[int]]:
        lower_64s = []
        upper_64s = []
        for block_hash in block_hash_list:
            low64, up64 = self.split_uint128(block_hash)
            lower_64s.append(low64)
            upper_64s.append(up64)
        return lower_64s, upper_64s

    def is_kv_exist(self, req_id: str, block_hash_list: list[int]) -> tuple[int, int]:
        """
        同步接口, 调用2层接口

        INPUT:
            block_hash_list: 待查询block key list
        OUTPUT:
            status (-1 failed) 或命中block个数
        """
        ret = 0
        hit_result = 0
        if self.device_type == "npu":
            block_key_list = self.batch_get_block_key(block_hash_list)
            ret, hit_result = rdma.aiv_exist_prefix(self.kvnsid, block_key_list)
        elif self.device_type == "cuda":
            hit_result = kvs_torch.kvcache_exist(self.kvnsid, block_hash_list)
            if hit_result < 0:
                ret = hit_result
                hit_result = 0
            pass

        return ret, hit_result

    def xds_get(
        self,
        req_id: str | int,
        mr_id_list: list[int],
        block_hash_list: list[int],
        hbm_addr_list: list[int],
        storage_offset_list: list[int],
        length_list: list[int],
        stream_id: int,
        *,
        block_key_list: list["rdma.BlockKey"] | None = None,
    ) -> int:
        """
        同步接口, 调用2层接口

        INPUT:
            req_id:                 字符串请求 ID 或预计算的整数 I/O ID
            mr_id_list:             kvcache base地址idx list
            block_hash_list:        待load的block key list
            block_key_list:         NPU 可复用的预转换 BlockKey 列表
            hbm_addr_list:          待load的block相对base地址的偏移list
            storage_offset_list:    block 在存储侧的偏移list
            length_list:            每一个block的长度

            tips: k/v用同一个key，对应block hash list放入两个相同key，对应不同的offset等值
        OUTPUT:
            submission status (0 on success, nonzero on failure)
            TODO：算子接口待回复out tensor在该接口内感知每个block的IO成功/失败情况
        """

        id = self._str_to_int_id(req_id) if isinstance(req_id, str) else req_id

        if self.device_type == "npu":
            if block_key_list is None:
                block_key_list = self.batch_get_block_key(block_hash_list)
            ret = rdma.aiv_get_batch(
                stream_id,
                id,
                mr_id_list,
                self.kvnsid,
                block_key_list,
                hbm_addr_list,
                storage_offset_list,
                length_list,
            )
        elif self.device_type == "cuda":
            output = [0] * len(mr_id_list)
            ret = kvs_torch.kvcache_get_batch(
                stream_id,
                id,
                mr_id_list,
                self.kvnsid,
                block_hash_list,
                hbm_addr_list,
                storage_offset_list,
                length_list,
                output,  # TODO: this output makes no sense
            )
            pass
        # CPU has already warned

        # logger.error(f"id {id} get ret: {ret}")
        return ret
        pass

    def xds_put(
        self,
        req_id: str | int,
        mr_id_list: list[int],
        block_hash_list: list[int],
        hbm_addr_list: list[int],
        storage_offset_list: list[int],
        length_list: list[int],
        stream_id: int,
        *,
        block_key_list: list["rdma.BlockKey"] | None = None,
    ) -> int:
        """
        同步接口, 调用2层接口

        INPUT:
            req_id:                 字符串请求 ID 或预计算的整数 I/O ID
            mr_id_list:             kvcache base地址idx list
            block_hash_list:        待存的block key list
            block_key_list:         NPU 可复用的预转换 BlockKey 列表
            hbm_addr_list:          待存的block相对base地址的偏移list
            storage_offset_list:    block 在存储侧的偏移list
            length_list:            每一个block的长度

            tips: k/v用同一个key，对应block hash list放入两个相同key，对应不同的offset等值
        OUTPUT:
            submission status (0 on success, nonzero on failure)
            TODO：算子接口待回复out tensor在该接口内感知每个block的IO成功/失败情况
        """

        id = self._str_to_int_id(req_id) if isinstance(req_id, str) else req_id

        if self.device_type == "npu":
            if block_key_list is None:
                block_key_list = self.batch_get_block_key(block_hash_list)
            ret = rdma.aiv_put_batch(
                stream_id,
                id,
                mr_id_list,
                self.kvnsid,
                block_key_list,
                hbm_addr_list,
                storage_offset_list,
                length_list,
            )
        elif self.device_type == "cuda":
            output = [0] * len(mr_id_list)
            ret = kvs_torch.kvcache_put_batch(
                stream_id,
                id,
                mr_id_list,
                self.kvnsid,
                block_hash_list,
                hbm_addr_list,
                storage_offset_list,
                length_list,
                output,  # TODO: this output makes no sense
            )
            pass
        # CPU has already warned

        # logger.error(f"id {id} put ret: {ret}")
        return ret
        pass

    def xds_wait(
        self, req_id: str | int, output_len: int, stream_id: int, record_event=None
    ) -> tuple[int, list[int]]:
        id = self._str_to_int_id(req_id) if isinstance(req_id, str) else req_id
        # logger.error(f"wait for task {id}")

        if self.device_type == "npu":
            ret, result = rdma.aiv_wait(
                stream_id, id, output_len, rdma.AivWaitMode.Block
            )
        elif self.device_type == "cuda":
            # currently cuda doesn't provide way to get result
            record_event.synchronize()
            ret = 0
            result = [0] * output_len
            pass
        # CPU has already warned

        # logger.error(f"id {id} wait ret: {ret}")
        return ret, result

    def get_knsid(self):
        m1 = hashlib.sha256(self.model_name.encode("utf-8")).hexdigest()
        return int(m1, 16)

    def _str_to_int_id(self, req_id_str: str) -> int:
        """将字符串 ID 转换为 4 字节无符号整数"""
        return zlib.crc32(req_id_str.encode()) & 0xFFFFFFFF
