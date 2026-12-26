class MilkerError(Exception):
    code = 1

class ConfigError(MilkerError):
    code = 2

class ExpectTimeout(MilkerError):
    code = 3

class PortError(MilkerError):
    code = 4

class SafetyError(MilkerError):
    code = 5

class VerifyError(MilkerError):
    code = 6

class PowerError(MilkerError):
    code = 7
