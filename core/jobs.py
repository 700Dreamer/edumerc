"""Bookkeeping for scheduled jobs: each run is recorded on its JobRun row."""
import functools
import logging
import traceback

from django.db.models import F
from django.utils import timezone

logger = logging.getLogger(__name__)


def tracked(name):
    """Record start, finish, result and errors of a scheduled job. The job's own behaviour is unchanged."""
    def decorate(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            from .models import JobRun
            started = timezone.now()
            try:
                JobRun.objects.update_or_create(name=name, defaults={'last_started_at': started})
            except Exception:
                logger.exception('Could not record the start of job %s', name)
            try:
                result = func(*args, **kwargs)
            except Exception as exc:
                _finish(name, ok=False, error=''.join(traceback.format_exception(exc))[-4000:])
                raise
            _finish(name, ok=True, result=str(result)[:500] if result is not None else '')
            return result
        return wrapper
    return decorate


def _finish(name, *, ok, result='', error=''):
    from .models import JobRun
    now = timezone.now()
    fields = {'last_finished_at': now, 'last_ok': ok, 'runs': F('runs') + 1}
    if ok:
        fields['last_result'] = result
    else:
        fields.update(last_error=error, last_failed_at=now, failures=F('failures') + 1)
    try:
        JobRun.objects.filter(name=name).update(**fields)
    except Exception:
        logger.exception('Could not record the end of job %s', name)
