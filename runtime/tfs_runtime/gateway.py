"""Ledger lifespan and control status for native ingress."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path

from fastapi import FastAPI

from sim.stack.admission_rpc import MAX_MESSAGE_BYTES, clock_id, parse_endpoint, tcp_endpoint
from sim.stack.admission_service import AdmissionState


def create_app(config, upstream, feedback_socket=None, event_log=None, *,
               feedback_endpoint=None, feedback_ready_file=None):
    state = AdmissionState(config,event_log)
    if feedback_socket and feedback_endpoint:
        raise ValueError('configure one admission listener')
    endpoint = feedback_endpoint or feedback_socket or (
        'dyn://tfs.ledger.control' if state.config['admission']['rpc_transport'] == 'dynamo'
        else 'tcp://127.0.0.1:28767')
    transport, address = parse_endpoint(endpoint, server=True)
    connections = set()

    def process(raw):
        try:
            if raw.get('op') == 'ping':
                response = dict(ok=True, service='admission', protocol=1)
            elif raw.get('op'):
                response = state.control(raw, transport=transport)
            else:
                state.receive(raw, transport=transport)
                response = dict(ok=True)
        except Exception as exc:
            error = f'feedback: {type(exc).__name__}: {exc}'
            if not hasattr(state, 'availability'):
                state.fatal = error
            state.log_event('feedback_error', error=error, scope='request')
            response = dict(ok=False, error=error)
        return dict(response, rpc_transport=transport)

    async def feedback(reader,writer):
        task = asyncio.current_task()
        connections.add(task)
        try:
            while line := await reader.readline():
                try:
                    if len(line) > MAX_MESSAGE_BYTES or not line.endswith(b'\n'):
                        raise ValueError('invalid admission request frame')
                    raw = json.loads(line)
                    response = process(raw)
                except Exception as exc:
                    error = f"feedback: {type(exc).__name__}: {exc}"
                    if not hasattr(state, 'availability'):
                        state.fatal = error
                    state.log_event("feedback_error",error=error, scope='frame')
                    response = dict(ok=False,error=error)
                response['rpc_transport'] = transport
                writer.write((json.dumps(response)+"\n").encode())
                await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, asyncio.CancelledError):
                pass
            connections.discard(task)

    @asynccontextmanager
    async def lifespan(app):
        path = Path(address) if transport == 'unix' else None
        native = None
        server = None
        if transport == 'dynamo':
            from sim.stack.dynamo_admission_rpc import DynamoAdmissionServer
            native = DynamoAdmissionServer(address, process, state.config['admission']['rpc_timeout_wall_s'])
            state.rpc_info = await native.start()
            state.rpc_info['clock_id'] = clock_id()
        elif path is not None:
            if path.exists():
                raise RuntimeError("feedback socket already exists; use a new run directory")
            server = await asyncio.start_unix_server(feedback,path=str(path),limit=MAX_MESSAGE_BYTES)
            bound = 'unix://'+str(path)
        else:
            server = await asyncio.start_server(feedback,*address,limit=MAX_MESSAGE_BYTES)
            host, port = server.sockets[0].getsockname()[:2]
            bound = tcp_endpoint(host,port)
        if native is None:
            state.rpc_info = dict(endpoint=bound,transport=transport,protocol='json-lines-v1',
                                  clock_id=clock_id(),persistent=True,tcp_nodelay=transport=='tcp')
        pump = asyncio.create_task(state.pump())
        try:
            if feedback_ready_file:
                ready = Path(feedback_ready_file)
                temporary = ready.with_suffix(ready.suffix+'.tmp')
                temporary.write_text(json.dumps(state.rpc_info)+'\n')
                temporary.replace(ready)
            yield
        finally:
            pump.cancel()
            await asyncio.gather(pump,return_exceptions=True)
            if state.routing_score is not None:
                state.routing_score.close()
            if native is not None:
                await native.close()
            if server is not None:
                server.close()
                await server.wait_closed()
            tasks = list(connections)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            if path is not None:
                path.unlink(missing_ok=True)
            if state.log:
                state.log.close()

    app = FastAPI(lifespan=lifespan)
    app.state.admission = state

    @app.get("/sim/admission")
    async def status():
        return state.snapshot()

    return app
