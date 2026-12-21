"""Configure an approved Amp origin and model preferences, without inference."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

from amp_client import AmpCallError, _child_environment, find_cli
from council_config import ConfigurationError, resolve_configuration, validate_configuration
from workspace import AMP_URL, HOME, ORIGIN_FILE, validate_origin


def available_models(origin):
    try:
        cli = find_cli()
    except AmpCallError as error:
        print(f'{error}. Install the approved Amp CLI on PATH for live reviews.')
        return None
    if input(f'Check the model list at {origin} without inference? [y/N] ').strip().lower() not in ('y', 'yes'):
        return None
    try:
        result = subprocess.run([cli, 'models', '--json'], timeout=30, check=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={**_child_environment(None), 'AMP_URL': origin})
        return {m['id'] for m in json.loads(result.stdout)['models'] if m['available']}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print('Could not read the model list. Check the URL, sign in with Amp and retry setup.')
        return None


def configure():
    print('Use the address of your approved Amp workspace. Never enter an API key.')
    while True:
        try:
            origin = validate_origin(input(f'Amp URL [{AMP_URL or "https://<workspace>.ampcode.app"}]: ') or AMP_URL)
            break
        except ValueError as error:
            print(error)

    folder = HOME / origin.removeprefix('https://')
    profile = folder / 'models.json'
    defaults = resolve_configuration(prompt='Check model selection', intake=True, run_defaults=True)
    models = dict(defaults['models'])
    helpers = ('intake', 'advocate', 'explainer')
    models.update({name: defaults[name]['model'] for name in helpers})
    if profile.exists():
        try:
            saved = resolve_configuration(profile, prompt='Check model selection', intake=True, run_defaults=True)
        except ConfigurationError:
            if input('Invalid model profile. Replace with defaults? [y/N] ').strip().lower() not in ('y', 'yes'):
                raise
        else:
            models.update(saved['models'])
            models.update({name: saved[name]['model'] for name in helpers if name in saved})
    available = available_models(origin)
    print('Models must be available in your Amp account:')
    for role, model in models.items():
        warning = ' (unavailable)' if available is not None and model not in available else ''
        print(f'  {role:12} {model}{warning}')
    if input('Change any models? [y/N] ').strip().lower() in ('y', 'yes'):
        if available:
            print('Available IDs:', ', '.join(sorted(available)))
        for role, default in models.items():
            while True:
                value = input(f'{role} [{default}]: ').strip() or default
                try:
                    validate_configuration({'prompt': 'Validate model', 'models': {'analyst': value}})
                    if available and value not in available:
                        print('Choose an available model ID.')
                        continue
                    models[role] = value
                    break
                except ConfigurationError as error:
                    print(error)
    if available is None:
        print('Access not checked. Sign in with Amp before live use.')
    elif set(models.values()) - available:
        print('Some models are unavailable. Rerun setup before live use.')
    else:
        print('All selected models appear in the available list.')
    config = {key: {'model': models.pop(key)} for key in helpers}
    config['models'] = models
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        candidate = Path(temp) / 'models.json'
        candidate.write_text(json.dumps(config, indent=2), encoding='utf-8')
        resolve_configuration(candidate, prompt='Offline setup check', run_defaults=True)
        candidate.replace(profile)
        address = Path(temp) / 'workspace.txt'
        address.write_text(origin, encoding='utf-8')
        address.replace(ORIGIN_FILE)

    print(f'Saved local settings for {origin}. No inference was requested.')
    print('Run .\\run.ps1 for a guided review or .\\run.ps1 -PrepareOnly for an offline check.')


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        try:
            find_cli()
        except AmpCallError as error:
            raise SystemExit(str(error))
        raise SystemExit(0)
    try:
        configure()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit('Setup cancelled.')
    except (ConfigurationError, OSError) as error:
        raise SystemExit(str(error))
