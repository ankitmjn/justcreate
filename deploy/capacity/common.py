"""Synthetic fixtures only. Never reads the developer's environment file."""
from pathlib import Path
from replylane.config import Settings

ROOT = Path('/persist/workspace')
ORIGIN = 'http://localhost:18050'
SECRET = 'capacity-test-synthetic-secret-not-a-real-credential'
META_SECRET = 'capacity-test-meta-secret'

def config():
    # Explicit construction avoids .env loading. HTTP is confined to a Docker
    # internal network and localhost. The production application runs live paths.
    return Settings(mode='live', data_dir=ROOT, secret=SECRET,
                    admin_password='synthetic-test-password', base_url=ORIGIN,
                    meta_app_id='capacity-app', meta_app_secret=META_SECRET,
                    meta_config_id='synthetic', meta_verify_token='synthetic')

def brief(i=0):
    return dict(title='Capacity bottle Reel', product='Example Bottle',
                audience='Indian commuters', objective='Show the bottle in a work bag.',
                cta='Explore the colours on the brand website.',
                key_points=['Available in three colours.', 'Capacity: 500 ml.'],
                required_wording=['Check care instructions before use.'],
                language='hinglish' if i % 2 else 'english', duration=30,
                avoid='Do not invent product claims.',
                creator_notes='force fallback' if i % 5 == 0 else 'conversational')

def versions(value):
    return dict(version=value['version'], brief_version=value['brief']['version'],
                agreement_version=value['agreement']['version'])
