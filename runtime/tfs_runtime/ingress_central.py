"""Launch native, metadata-only TFS control."""
import argparse
import json
import os
from pathlib import Path


def main():
    import uvicorn
    from tfs_runtime.central import create_app
    from .ingress_control import install_routes

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--admission-endpoint', required=True)
    parser.add_argument('--event-log', required=True, type=Path)
    parser.add_argument('--ready-file', required=True, type=Path)
    parser.add_argument('--score-ready', required=True, type=Path)
    parser.add_argument('--port', type=int, default=28766)
    parser.add_argument('--host', default='127.0.0.1')
    # Accept the legacy launcher's arguments without loading a tokenizer or proxy.
    parser.add_argument('--tokenizer')
    parser.add_argument('--upstream')
    parser.add_argument("--alpha", type=float, help="Waiting-score factor in [0,1]; defaults to config")
    parser.add_argument("--dev", action="store_true", help="Unlimited heavy-read permits")
    args = parser.parse_args()
    secret = os.environ['DYN_TIER_PROFILE_TOKEN']
    if not secret:
        raise ValueError('empty internal authentication token')
    os.environ['SIM_STACK_ROUTING_SCORE_READY'] = str(args.score_ready.resolve())
    os.environ['SIM_STACK_TIER_PROFILE_TOKEN'] = secret
    os.environ['TFS_NATIVE_INGRESS'] = '1'
    app = create_app(json.loads(args.config.read_text()), '', tokenizer=None,
        endpoint=args.admission_endpoint, event_log=args.event_log,
        ready_file=args.ready_file, alpha=args.alpha, dev=args.dev)
    install_routes(app, app.state.admission, secret)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == '__main__':
    main()
