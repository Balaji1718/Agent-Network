from ..repositories.feedback_learning import process_feedback_batch, process_trust_evidence


class LearningWorker:
    def __init__(self, pool, settings):
        self.pool = pool
        self.settings = settings

    def run_once(self) -> dict[str, int]:
        with self.pool.connection() as connection:
            feedback = process_feedback_batch(
                connection, limit=self.settings.learning_batch_size, settings=self.settings,
            )
            trust = process_trust_evidence(connection, limit=self.settings.learning_batch_size)
        return {**feedback, "trust_evidence_applied": trust}
