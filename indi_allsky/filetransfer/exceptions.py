class AuthenticationFailure(Exception):
    pass


class ConnectionFailure(Exception):
    pass


class RateLimitFailure(ConnectionFailure):
    pass


class TransferFailure(Exception):
    pass


class PermissionFailure(Exception):
    pass


class CertificateValidationFailure(Exception):
    pass
