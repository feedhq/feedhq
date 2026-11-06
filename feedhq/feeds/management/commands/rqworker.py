import os

import sentry_sdk
from rq import Queue, Worker
from structlog import get_logger

from . import SentryCommand
from ....utils import get_redis_connection

logger = get_logger(__name__)


def sentry_handler(job, *exc_info):
    extra = {
        'job_id': job.id,
        'func': job.func,
        'args': job.args,
        'kwargs': job.kwargs,
        'description': job.description,
    }
    logger.info("job exception", exc_info=exc_info, **extra)
    if 'SENTRY_DSN' not in os.environ:
        # Don't escalate to other handlers
        return False
    with sentry_sdk.configure_scope() as scope:
        for key, value in extra.items():
            scope.set_extra(key, value)
        sentry_sdk.capture_exception()
    return False


class Command(SentryCommand):
    help = "Run a RQ worker on selected queues."

    def add_arguments(self, parser):
        parser.add_argument('queues', nargs='+')
        parser.add_argument('--burst', dest='burst', action='store_true',
                            default=False,
                            help='Run the worker in burst mode')

    def handle_sentry(self, *args, **options):
        conn = get_redis_connection()
        queues = [Queue(name, connection=conn)
                  for name in options['queues']]
        worker = Worker(queues, connection=conn,
                        exception_handlers=[sentry_handler])
        worker.work(burst=options['burst'])
