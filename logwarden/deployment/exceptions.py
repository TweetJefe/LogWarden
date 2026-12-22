from logwarden.deployment.state import FailureCode


class SSHError(Exception):
    def __init__(self, code: FailureCode):
        self.code = code
        super().__init__(code.value)
