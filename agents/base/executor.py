class ClarificationNeeded(Exception):
    def __init__(self, question: str):
        self.question = question
        super().__init__(question)