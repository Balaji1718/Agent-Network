from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.services.routing_providers import Verdict
from app.workers import comment_moderation_worker
from app.workers.events import Failure


@pytest.mark.parametrize('verdict,code,job_status', [
    (Verdict(verdict='REJECT', reason='INJECTION'), 'rejected_injection', 'COMPLETED'),
    (Verdict(verdict='UNCERTAIN', reason='UNCERTAIN'), 'uncertain_moderation', 'FAILED'),
    (None, 'moderation_provider_failure', 'FAILED'),
])
def test_unsafe_or_unavailable_comment_moderation_fails_closed(monkeypatch, verdict, code, job_status):
    settings = Settings(_env_file=None, worker_max_attempts=1)
    claim = {'comment_id':uuid4(), 'claim_token':uuid4(), 'attempt_count':1}
    context = {'moderation_status':'PENDING', 'post_moderation_status':'APPROVED', 'expired':False,
               'route_visible':True, 'content':'Synthetic untrusted moderation input.'}
    results = []
    repository = comment_moderation_worker.comment_moderation
    monkeypatch.setattr(repository, 'lock_claim', lambda *_args: {'attempt_count':1})
    monkeypatch.setattr(repository, 'comment_context', lambda *_args: context)
    monkeypatch.setattr(repository, 'finish', lambda *_args, **kwargs: results.append(kwargs))

    def moderate(received):
        assert received is context
        if verdict is None:
            raise Failure(code)
        return verdict

    pool = SimpleNamespace(connection=lambda: nullcontext(object()))
    outcome = comment_moderation_worker.CommentModerationWorker(pool, SimpleNamespace(moderate_comment=moderate), settings).process(claim)
    assert outcome.code == code
    assert len(results) == 1 and results[0]['status'] == job_status and results[0]['moderation_status'] == 'REJECTED'
