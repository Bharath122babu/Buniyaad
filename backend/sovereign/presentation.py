"""Trusted presentation projection. No generated HTML, scripts or UI execution."""
import json


def observation_view(event, result=None):
    """Project the same durable observation into live and restored UI views."""
    result = result if result is not None else event.get('result', {})
    name = event.get('tool', '')
    status = event.get('status', 'recorded')
    title = f'{name}  ·  {status.upper()}'
    metadata = {k: v for k, v in result.items()
                if k not in ('text', 'output', 'diff', 'items', 'entries', 'matches', 'files')}
    summary = json.dumps(metadata, ensure_ascii=False, indent=2)
    panel = 'Activity'
    detail = summary
    if name in ('write_code', 'edit_code', 'patch_many', 'git_read'):
        panel = 'Changes'
        diff = result.get('diff') or '\n'.join(f.get('diff', '') for f in result.get('files', []) if isinstance(f, dict)) or result.get('output', '')
        detail += '\n' + diff[:24000]
    elif name in ('check_code', 'language', 'terminal', 'run_python_tests', 'run_test_command', 'isolated_python_tests'):
        panel = 'Checks'
        detail += '\n' + str(result.get('output', result.get('detail', result.get('items', ''))))[:16000]
    elif name in ('read_source', 'inspect_image', 'retrieve_sources', 'search_source', 'index_sources'):
        panel = 'Evidence'
        detail += '\n' + str(result.get('text', result.get('matches', '')))[:16000]
    elif name == 'create_office':
        panel = 'Deliverables'
    elif name in ('read_code', 'read_result', 'calculate'):
        detail += '\n' + str(result.get('text', result.get('value', '')))[:8000]
    return {'title': title, 'summary': summary[:4000], 'panel': panel, 'detail': detail,
            'path': result.get('path'), 'revision': result.get('revision'),
            'kind': 'artifact' if name == 'create_office' else 'observation'}
