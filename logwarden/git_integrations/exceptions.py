from logwarden.git_integrations.enums import GitProviderErrorCode


class GitConnectionNotFoundError(Exception):
    pass


class GitConnectionConflictError(Exception):
    pass


class GitCredentialError(Exception):
    pass


class GitProviderError(Exception):
    def __init__(self, code: GitProviderErrorCode):
        self.code = code
        super().__init__(code.value)
