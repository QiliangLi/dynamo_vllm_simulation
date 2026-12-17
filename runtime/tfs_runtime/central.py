"""Dynamo native ingress control service."""

from tfs_runtime.config import validate


def create_app(config, upstream, *, tokenizer, endpoint, event_log, ready_file=None, alpha=None, dev=False):
    import sim.stack.routing_accounting as routing
    from tfs_runtime.gateway import create_app as create_reference_app
    from tfs_runtime.score_client import AsyncScoreClient
    from tfs_runtime.transport import install as install_transport

    install_transport()
    routing.ScoreClient = AsyncScoreClient
    from copy import deepcopy
    config = deepcopy(config)
    if alpha is not None:
        config.setdefault("routing_accounting", {})["waiting_factor"] = alpha
    if dev:
        config.setdefault("admission", {})["dev_mode"] = True
    config = validate(config)
    app = create_reference_app(config, upstream, feedback_endpoint=endpoint,
                               event_log=event_log, feedback_ready_file=ready_file)
    app.state.tokenizer = tokenizer
    app.state.admission.log_event("central_mode",
        dev_mode=config["admission"]["dev_mode"],
        alpha=config["routing_accounting"]["waiting_factor"])
    return app


def main():
    from tfs_runtime.ingress_central import main as native_main
    return native_main()


if __name__ == "__main__":
    main()
