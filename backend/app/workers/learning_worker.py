from ..repositories.feedback_learning import process_feedback_batch, process_trust_evidence


class LearningWorker:
    def __init__(self, pool, settings):
        self.pool = pool
        self.settings = settings

    def run_once(self, *, agent_ids=None) -> dict[str, int]:
        with self.pool.connection() as connection:
            feedback = process_feedback_batch(
                connection, limit=self.settings.learning_batch_size, settings=self.settings, agent_ids=agent_ids,
            )
            trust = process_trust_evidence(connection, limit=self.settings.learning_batch_size, agent_ids=agent_ids)
        return {**feedback, "trust_evidence_applied": trust}
