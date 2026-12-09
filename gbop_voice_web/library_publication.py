"""Local publisher helper; never deploys a Site or sends a Discord message.

Call after owner approval, successful native Sites deployment, and anonymous
lesson QA. Publish its output with the same approved library update. The bot
only monitors the resulting fixed-origin manifest, not arbitrary caller URLs.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

from gbop_voice_web.library_announcements import PROJECT, parse_manifest, public_url, seed, utc


def add_publication(manifest, lesson, approval, publication, *, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    parse_manifest(manifest, now=now)
    url = public_url(lesson['url'])
    if (approval.get('approved') is not True or approval.get('library_id') != PROJECT
            or approval.get('lesson_id') != lesson['lesson_id'] or approval.get('url') != url
            or publication.get('status') != 'succeeded' or publication.get('url') != url
            or publication.get('audience') != 'public'
            or publication.get('anonymous_player_verified') is not True
            or publication.get('playback_qa_passed') is not True
            or not utc(publication['published_at']) <= utc(publication['verified_at']) <= now):
        raise ValueError('Approved publication and anonymous playback QA are required')
    if lesson['lesson_id'] in {x['lesson_id'] for x in seed()['lessons']}:
        raise ValueError('Existing six lessons are silent seed entries')
    row = {**lesson, 'url': url, 'approved': True, 'audience': 'public',
           'approval_ref': approval['receipt_id'], 'approved_at': approval['approved_at'],
           'publication_status': 'succeeded', 'deployment_id': publication['deployment_id'],
           'published_at': publication['published_at']}
    updated = deepcopy(manifest)
    prior = next((x for x in updated['lessons'] if x['lesson_id'] == row['lesson_id']), None)
    if prior:
        if prior.get('url') not in (None, url):
            raise ValueError('A permanent lesson ID cannot be moved to another URL')
        updated['lessons'][updated['lessons'].index(prior)] = row
    else:
        updated['lessons'].append(row)
    parse_manifest(updated, now=now)
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('manifest', 'lesson', 'approval', 'publication', 'output'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    if args.output.resolve() in {p.resolve() for p in (args.manifest, args.lesson, args.approval, args.publication)}:
        parser.error('Write a separate review artifact; preserve inputs')
    value = add_publication(*(json.loads(p.read_text()) for p in
        (args.manifest, args.lesson, args.approval, args.publication)))
    # Exclusive create prevents an uncertain retry from overwriting reviewed work.
    with args.output.open('x') as out:
        out.write(json.dumps(value, indent=2, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main()
