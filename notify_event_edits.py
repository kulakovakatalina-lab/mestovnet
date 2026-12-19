"""Confirm editor operations against the public site before notifying the Worker."""
import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from apply_event_edits import verified_results

SITE = 'https://mestov.net'


def deliver(results, expected_revision, worker_url, token, *, failed=False, client=None):
    if not results:
        return []
    url = urlsplit(worker_url)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment or not token:
        raise ValueError('Valid Worker URL and existing sync token are required')
    own = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=False)
    try:
        if failed:
            confirmed = [{**r, 'status':'rejected', 'reason':r.get('reason') or 'Выпуск завершился ошибкой; изменения не подтверждены'} for r in results]
        else:
            deployment = client.get(SITE+'/deployment.json'); deployment.raise_for_status()
            events = client.get(SITE+'/events.json'); events.raise_for_status()
            confirmed = verified_results(results, events.json(), deployment.json().get('revision'), expected_revision)
        for item in confirmed:
            response = client.post(worker_url.rstrip('/')+'/moderation/edit-result',
                                   headers={'Authorization':'Bearer '+token}, json=item)
            if response.status_code != 200:
                raise RuntimeError(f'Worker result callback failed: HTTP {response.status_code}')
        return confirmed
    finally:
        if own:
            client.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results',type=Path,required=True)
    parser.add_argument('--revision',default='')
    parser.add_argument('--failed',action='store_true')
    args=parser.parse_args()
    results=json.loads(args.results.read_text(encoding='utf-8'))
    confirmed=deliver(results,args.revision,os.environ.get('MODERATION_WORKER_URL',''),
                      os.environ.get('MODERATION_SYNC_TOKEN',''),failed=args.failed)
    print(f'Editor results delivered: {len(confirmed)}')


if __name__=='__main__':
    main()
