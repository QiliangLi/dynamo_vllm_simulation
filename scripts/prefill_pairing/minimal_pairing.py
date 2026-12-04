"""Batch accounting and native queue removal shared by V2 and its successors."""

from sim.stack.prefill_batching import PrefillBatch


class MinimalPrefillBatch(PrefillBatch):
    def __init__(self, scheduler, running, scheduled_tokens):
        super().__init__(scheduler, running, scheduled_tokens)
        self.first_pick = True

    def profile(self, request):
        return self.scheduler._batch_hint_profiles.profile(request)

    def add(self, computed_tokens, new_tokens, remote_tokens):
        self.shapes.append((computed_tokens, new_tokens))
        self.compute_s = self.batch_duration(self.shapes)
        self.read_bytes += remote_tokens * self.bytes_per_token

    @staticmethod
    def take(queue, request):
        """Remove the selected request when the native path would pop its head."""
        if request is queue.peek_request():
            return queue.pop_request()
        queue.remove_request(request)
        return request
