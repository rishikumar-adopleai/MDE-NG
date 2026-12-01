import logging
from contextvars import ContextVar

request_id: ContextVar[str] = ContextVar("request_id", default="-")


class MultipartLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        correlation = request_id.get()
        if correlation != "-":
            record.msg = "Multipart parser diagnostic. request_id=%s"
            record.args = (correlation,)
            record.exc_info = record.exc_text = record.stack_info = None
        return True
