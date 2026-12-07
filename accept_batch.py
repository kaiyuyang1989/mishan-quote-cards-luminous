#!/usr/bin/env python3
"""Review a candidate batch, then admit explicit IDs to the independent V4 gallery.

This script checks machine evidence and file identity. Human visual review of
each selected JPG is required before passing --apply.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urlparse

from PIL import Image
import zxingcpp

DELIVERY = Path('/Users/mac/Downloads/米杉著作金句卡片_晨光升级版_发布目录')
BASE = Path('/Users/mac/Downloads/米杉著作金句卡片_自然光升级版_发布目录/发布总表.json')
V3_PHOTOS = Path('/Users/mac/Downloads/米杉著作金句卡片_053风格升级/已验收摄影来源.json')
QR = 'http://weixin.qq.com/r/QBPG3qvE6vaVre_990ZS'


def read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def sha(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def photo_key(url: str):
    """Match the same photo across localized pages and direct image URLs."""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    path = unquote(parsed.path.rstrip('/'))
    if host.endswith('flickr.com'):
        match = re.search(r'/photos/[^/]+/(\d{10,})(?:/|$)', path)
        if match:
            return 'flickr:' + match.group(1)
    if host.endswith('wikimedia.org'):
        match = re.search(r'\((\d{10,})\)\.(?:jpe?g|png)$', path, re.I)
        if match:
            return 'flickr:' + match.group(1)
    if host.endswith('pexels.com'):
        direct = re.search(r'/photos/(\d+)(?:/|$)', path)
        page = re.search(r'/(?:photo|foto)/(?:[^/]*-)?(\d{4,})$', path)
        match = direct or page
        if match:
            return 'pexels:' + match.group(1)
    if host.endswith('unsplash.com') and '/photos/' in path:
        token = re.search(r'([A-Za-z0-9_-]{11})$', path)
        if token:
            return 'unsplash:' + token.group(1)
    return (host + path).lower()


def validate_award(record: dict, ident: str) -> None:
    """New cards must use the awarded work, rather than a prizewinning photographer."""
    page = record.get('official_award_page') or record.get('award_page')
    rank = record.get('work_level_award') or record.get('award_rank')
    verification = record.get('work_level_award_evidence') or record.get('award_verification')
    if not page or not rank or not verification:
        raise ValueError(f'{ident}: missing work-level award page, result, or image match')
    original_rank = record.get('award_rank_original') or ''
    disqualified_rank = r'(?i)shortlist|selected|finalist|honou?rable\s+mention|top\s*\d+|入围|精选|荣誉提名|未找到|无作品级|不标注'
    if any(re.search(disqualified_rank, str(value)) for value in (rank, original_rank)):
        raise ValueError(f'{ident}: selection or unknown award is not a prize')
    if re.search(r'(?i)top\s*\d+\s*winner', str(verification)):
        raise ValueError(f'{ident}: evidence describes a Top-N selection, not an eligible prize')
    if not re.search(r'(?i)(?:\b(?:1st|2nd|3rd|4th|5th)\s+(?:place|prize)\b|\bgrand\s+prize\b|\bwinner\b|\brunner[\s-]?up\b|\bbest\s+photo\b|\b(?:first|second|third|fourth|fifth)\s+prize\b|第[一二三四五]名|[12345]等奖)', str(rank)):
        raise ValueError(f'{ident}: rank does not identify a winner or placed work')
    if not str(page).startswith('https://'):
        raise ValueError(f'{ident}: official award page must be HTTPS')


def split_caption_and_photo_credit(caption: str, record: dict, ident: str) -> tuple[str, bool]:
    """Keep the sharing question concise while preserving required CC BY credit."""
    question, separator, credit = caption.partition('\n\n')
    if str(record.get('license', '')).strip().startswith(('CC BY ', 'CC BY-SA ')):
        if not separator or not credit:
            raise ValueError(f'{ident}: CC BY or CC BY-SA photo needs a source and license note after the question')
        required = (record['photographer'], record['photo_url'], record['license_url'])
        if not all(piece in credit for piece in required):
            raise ValueError(f'{ident}: photo note needs photographer, original URL, and license URL')
        if not any(word in credit for word in ('改作', '裁切', '调光', '延展')):
            raise ValueError(f'{ident}: photo note must identify the adaptation')
        return question.strip(), True
    if separator:
        raise ValueError(f'{ident}: unexpected note after the sharing question')
    return caption.strip(), False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate_dir', type=Path)
    parser.add_argument('ids', nargs='+', help='Only the IDs already visually approved by a person')
    parser.add_argument('--source-record', type=Path, help='Defaults to candidate_dir/摄影来源记录.json')
    parser.add_argument('--caption-revision', action='append', default=[], metavar='ID',
                        help='Explicitly approve a reviewed question that improves the V3 copy for this ID')
    parser.add_argument('--apply', action='store_true', help='Copy files and update the formal publication list')
    args = parser.parse_args()
    folder = args.candidate_dir
    source_file = args.source_record or folder / '摄影来源记录.json'
    qa_rows = {row['id']: row for row in read_json(folder / '视觉检查.json')}
    sources = read_json(source_file)
    baseline = {row['id']: row for row in read_json(BASE)}
    v3_photos = read_json(V3_PHOTOS)
    approved = read_json(DELIVERY / '已验收编号.json')
    current_sources = read_json(DELIVERY / '摄影来源记录.json')
    if len(args.ids) != len(set(args.ids)):
        raise ValueError('Repeated input ID')
    if len(args.caption_revision) != len(set(args.caption_revision)) or not set(args.caption_revision) <= set(args.ids):
        raise ValueError('Caption revision IDs must be unique and included in this batch')
    if not isinstance(sources, dict):
        raise ValueError('Photo source records must be keyed by card ID')
    checks = []
    batch_urls = set()
    batch_hashes = set()
    for ident in args.ids:
        if ident not in baseline or ident not in qa_rows or ident not in sources:
            raise ValueError(f'{ident}: missing baseline, QA, or source record')
        row, record = qa_rows[ident], sources[ident]
        jpg, txt = folder / f'{ident}.jpg', folder / f'{ident}.txt'
        if not jpg.is_file() or not txt.is_file():
            raise FileNotFoundError(f'{ident}: missing JPG/TXT pair')
        if row.get('image_sha256') != sha(jpg):
            raise ValueError(f'{ident}: candidate image changed after QA')
        if not all(row.get(field) is True for field in ('quote_exact', 'attribution_exact', 'caption_exact')):
            raise ValueError(f'{ident}: quote, attribution, or caption check failed')
        caption = txt.read_text(encoding='utf-8').strip()
        question, photo_credit = split_caption_and_photo_credit(caption, record, ident)
        caption_revised = question != baseline[ident]['caption'].strip()
        if caption_revised:
            if ident not in args.caption_revision:
                raise ValueError(f'{ident}: caption differs from official V3 copy; review and pass --caption-revision {ident}')
            if row.get('caption') != question or not row.get('caption_review'):
                raise ValueError(f'{ident}: revised caption needs matching QA text and editorial reason')
        elif ident in args.caption_revision:
            raise ValueError(f'{ident}: caption revision was requested, but the caption is unchanged')
        if not question.startswith('#' + baseline[ident]['group'] + '\n') or not question.endswith('？'):
            raise ValueError(f'{ident}: sharing question needs the matching book tag and a final question mark')
        if photo_credit and row.get('photo_credit_review') is not True:
            raise ValueError(f'{ident}: CC BY photo note needs a reviewed QA flag')
        if not all(row.get('qr_scans', {}).get(str(size)) for size in (1080, 720, 480)):
            raise ValueError(f'{ident}: QR evidence incomplete')
        contrast = row.get('contrast_p10', {})
        if contrast.get('body', 0) < 7.0:
            raise ValueError(f'{ident}: body text contrast below 7.0')
        if min(contrast.get('brand', 0), contrast.get('signature', 0)) < 4.5:
            raise ValueError(f'{ident}: brand or signature contrast below 4.5')
        if row.get('font_size', 0) < 48:
            raise ValueError(f'{ident}: body font below 48px')
        if row.get('photo') != record.get('photo_url') or row.get('photographer') != record.get('photographer'):
            raise ValueError(f'{ident}: photo provenance differs from QA')
        for field in ('photo_url', 'photographer', 'license', 'license_url', 'local_source', 'download_sha256'):
            if not record.get(field):
                raise ValueError(f'{ident}: missing photo source field {field}')
        validate_award(record, ident)
        source = Path(record['local_source'])
        if not source.is_file() or sha(source) != record['download_sha256']:
            raise ValueError(f'{ident}: original photo missing or SHA mismatch')
        key = photo_key(record['photo_url'])
        colliding = [other for other, data in current_sources.items()
                     if other != ident and photo_key(data['photo_url']) == key]
        if colliding:
            raise ValueError(f'{ident}: photo source already used by {colliding}')
        same_original = [other for other, data in current_sources.items()
                         if other != ident and data.get('download_sha256') == record['download_sha256']]
        if same_original:
            raise ValueError(f'{ident}: identical original photo already used by {same_original}')
        if key in batch_urls:
            raise ValueError(f'{ident}: photo source repeated in this batch')
        if record['download_sha256'] in batch_hashes:
            raise ValueError(f'{ident}: identical original photo repeated in this batch')
        batch_urls.add(key)
        batch_hashes.add(record['download_sha256'])
        v3_collision = [other for other, data in v3_photos.items()
                        if other != ident and photo_key(data['photo']) == key]
        if v3_collision:
            raise ValueError(f'{ident}: photo source already used by V3 {v3_collision}')
        with Image.open(jpg) as img:
            if img.size != (1080, 1080) or img.format != 'JPEG':
                raise ValueError(f'{ident}: expected 1080x1080 JPG')
            for size in (1080, 720, 480, 390):
                check = img if size == 1080 else img.resize((size, size), Image.Resampling.LANCZOS)
                if QR not in [code.text for code in zxingcpp.read_barcodes(check)]:
                    raise ValueError(f'{ident}: QR cannot be read at {size}px')
        previous = DELIVERY / '卡片' / jpg.name
        checks.append({'id': ident, 'image_sha256': sha(jpg), 'caption_sha256': sha(txt),
                       'caption_revised_from_v3': caption_revised,
                       'photo_credit_in_caption': photo_credit,
                       'caption_review': row.get('caption_review') if caption_revised else None,
                       'previous_image_sha256': sha(previous) if previous.exists() else None,
                       'photo_url': record['photo_url'], 'body_font_size': row['font_size'],
                       'contrast_p10': row['contrast_p10'], 'qr_scans': row['qr_scans']})
    print(json.dumps({'candidate_dir': str(folder), 'count': len(checks), 'checks': checks}, ensure_ascii=False, indent=2))
    if not args.apply:
        print('Dry run only. Visually review every image, then rerun with --apply.')
        return
    stamp = dt.datetime.now().astimezone().strftime('%Y%m%d_%H%M%S_%f')
    backup_dir = DELIVERY / '旧图备份' / f'{stamp}_{len(checks)}张'
    previous_sources = {}
    for ident in args.ids:
        for ext in ('jpg', 'txt'):
            source = folder / f'{ident}.{ext}'
            destination = DELIVERY / '卡片' / source.name
            if destination.exists():
                backup_dir.mkdir(parents=True, exist_ok=True)
                backup = backup_dir / source.name
                shutil.copy2(destination, backup)
                if sha(destination) != sha(backup):
                    raise ValueError(f'{ident}: previous {ext} backup differs')
            shutil.copy2(source, destination)
            if sha(source) != sha(destination):
                raise ValueError(f'{ident}: delivery copy differs')
        if ident in current_sources:
            previous_sources[ident] = current_sources[ident]
        source_record = sources[ident]
        current_sources[ident] = {
            **source_record,
            'official_award_page': source_record.get('official_award_page') or source_record.get('award_page'),
            'work_level_award': source_record.get('work_level_award') or source_record.get('award_rank'),
            'work_level_award_evidence': source_record.get('work_level_award_evidence') or source_record.get('award_verification'),
            'caption_revision_from_v3': ident in args.caption_revision,
            'caption_revision_reason': qa_rows[ident].get('caption_review') if ident in args.caption_revision else None,
            'status': '正式目录已验收；网站发布待逐字节确认；文案待小扎发送',
        }
        if ident not in approved:
            approved.append(ident)
    if previous_sources:
        (backup_dir / '原摄影来源记录.json').write_text(
            json.dumps(previous_sources, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (DELIVERY / '已验收编号.json').write_text(json.dumps(approved, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (DELIVERY / '摄影来源记录.json').write_text(json.dumps(current_sources, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    logdir = DELIVERY / '验收记录'
    logdir.mkdir(exist_ok=True)
    (logdir / f'{stamp}_{len(checks)}张.json').write_text(
        json.dumps({'reviewed_at': dt.datetime.now().astimezone().isoformat(),
                    'status': '正式目录已验收；文案待小扎发送',
                    'source_file': str(source_file), 'backup_dir': str(backup_dir) if previous_sources else None,
                    'checks': checks}, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8')
    print(f'Accepted {len(checks)} cards; formal total {len(approved)}.')


if __name__ == '__main__':
    main()
