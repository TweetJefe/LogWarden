import re

SENSITIVE = re.compile(
    r"authorization|proxy-authorization|cookie|bearer\s+|basic\s+[A-Za-z0-9+/=]+|"
    r"pass(?:word|wd|phrase)|\bpwd\b|(?:api|access|private|secret|signing)[_ -]?key|"
    r"token|secret|credential|session[_ -]?id|\b(?:key|pin)\s*[:=]|-----BEGIN .*?PRIVATE KEY-----|"
    r"\b[a-z][a-z0-9+.-]{0,20}://[^\s/]+@|\bsk-[\w-]{8,}|\bgh[pousr]_[\w]+|github_pat_|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    re.IGNORECASE,
)
