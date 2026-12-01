"""Run the fixed local workflow engine with bounded I/O and execution time."""

from concurrent.futures import ThreadPoolExecutor
from subprocess import PIPE, CalledProcessError, Popen, TimeoutExpired
from tempfile import TemporaryFile

MAX_STATE_BYTES = 96 * 1024 * 1024
MAX_DIAGNOSTIC_BYTES = 4096
ENGINE_TIMEOUT_SECONDS = 30


def _read_output(pipe, limit: int, process: Popen, *, reject_excess: bool) -> bytearray:
    output = bytearray()
    while chunk := pipe.read(65536):
        remaining = limit - len(output)
        if reject_excess and len(chunk) > remaining:
            process.kill()
            raise ValueError("Workflow output exceeds its configured size limit.")
        if remaining:
            output.extend(chunk[:remaining])
    return output


def run_local_engine(command: list[str], payload: bytes, environment: dict[str, str]) -> bytearray:
    if len(payload) > MAX_STATE_BYTES:
        raise ValueError("Workflow input exceeds its configured size limit.")
    with TemporaryFile() as source:
        source.write(payload)
        source.seek(0)
        with (
            Popen(
                command, stdin=source, stdout=PIPE, stderr=PIPE, shell=False, env=environment
            ) as process,
            ThreadPoolExecutor(max_workers=2) as workers,
        ):
            output = workers.submit(
                _read_output, process.stdout, MAX_STATE_BYTES, process, reject_excess=True
            )
            diagnostic = workers.submit(
                _read_output, process.stderr, MAX_DIAGNOSTIC_BYTES, process, reject_excess=False
            )
            try:
                status = process.wait(timeout=ENGINE_TIMEOUT_SECONDS)
            except TimeoutExpired:
                process.kill()
                process.wait()
                raise
            data = output.result()
            if status:
                raise CalledProcessError(status, command, stderr=diagnostic.result())
    return data
