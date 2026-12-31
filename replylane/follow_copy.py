"""Creator facing follow messages shared by the editor and the sender."""
import json
import re


FIELDS = {
    'opening_text': ('Opening message', 640),
    'opening_button': ('Opening button', 20),
    'follow_text': ('Follow reminder', 640),
    'profile_button': ('Profile button', 20),
    'check_button': ('Follow confirmation button', 20),
}


def defaults(username):
    return {
        'opening_text': 'Thanks for your comment! These details are for my followers. Tap below to get them.',
        'opening_button': 'Send me the details',
        'follow_text': f'Please follow @{username}, then tap “I’m following” so I can check and send the details. If you just followed, give Instagram a moment to update.',
        'profile_button': 'Visit Profile',
        'check_button': "I'm following ✅",
    }


def saved_copy(raw, username):
    return {**defaults(username), **json.loads(raw or '{}')}


def validate_copy(value, base):
    if not isinstance(value, dict) or value.keys() - FIELDS.keys():
        raise ValueError('Enter the follow messages and button labels in the editor.')
    result = {**base, **value}
    for key, (label, limit) in FIELDS.items():
        text = result[key]
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f'{label} cannot be empty.')
        text = text.strip()
        # Match browser maxlength counting, including emoji that use surrogate pairs.
        try:
            length = len(text.encode('utf-16-le')) // 2
        except UnicodeEncodeError:
            raise ValueError(f'{label} contains an unsupported character.') from None
        if length > limit:
            raise ValueError(f'{label} must be {limit} characters or fewer.')
        forbidden = r'[\x00-\x1f\x7f]' if key.endswith('_button') else r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]'
        if re.search(forbidden, text):
            raise ValueError(f'{label} contains an unsupported character.')
        result[key] = text
    return result
