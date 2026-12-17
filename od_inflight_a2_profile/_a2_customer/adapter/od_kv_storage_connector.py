"""Expose A2's two KV-event callbacks without replacing customer operations."""

from ._a2_customer.upstream.od_kv_storage_connector import OdKvStorageConnector as CustomerConnector


class OdKvStorageConnector(CustomerConnector):
    def get_kv_connector_kv_cache_events(self):
        return self.worker.get_kv_connector_kv_cache_events()

    def take_events(self):
        return self.scheduler.take_events()
