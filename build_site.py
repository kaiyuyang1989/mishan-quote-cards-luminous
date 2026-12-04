#!/usr/bin/env python3
"""Copy only formally approved V4 JPG/TXT pairs into the independent site."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from PIL import Image
import zxingcpp
from accept_batch import split_caption_and_photo_credit

ROOT = Path(__file__).resolve().parent
DELIVERY = Path('/Users/mac/Downloads/米杉著作金句卡片_晨光升级版_发布目录')
BASE = Path('/Users/mac/Downloads/米杉著作金句卡片_自然光升级版_发布目录/发布总表.json')
QR = 'http://weixin.qq.com/r/QBPG3qvE6vaVre_990ZS'


def read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_qr(image: Image.Image, ident: str) -> None:
    for size in (1080, 720, 480):
        test = image if size == 1080 else image.resize((size, size))
        found = [result.text for result in zxingcpp.read_barcodes(test)]
        if QR not in found:
            raise ValueError(f'{ident}: QR decode failed at {size}px')


def mobile_qa_by_image() -> set[tuple[str, str]]:
    """Only publish images admitted after the phone readability review."""
    passed = set()
    for path in (DELIVERY / '验收记录').glob('*.json'):
        for row in read_json(path).get('checks', []):
            contrast = row.get('contrast_p10', {})
            if (row.get('body_font_size', 0) >= 48
                    and contrast.get('body', 0) >= 7.0
                    and min(contrast.get('brand', 0), contrast.get('signature', 0)) >= 4.5
                    and all(row.get('qr_scans', {}).get(str(size)) for size in (1080, 720, 480))):
                passed.add((row['id'], row['image_sha256']))
    return passed


def main() -> None:
    approved = read_json(DELIVERY / '已验收编号.json')
    sources = read_json(DELIVERY / '摄影来源记录.json')
    previous_manifest = ROOT / '发布总表.json'
    published_sha = ({row['id']: row.get('image_sha256') for row in read_json(previous_manifest)}
                     if previous_manifest.exists() else {})
    if not isinstance(approved, list) or len(set(approved)) != len(approved):
        raise ValueError('Approved IDs must be a unique list')
    source_rows = read_json(BASE)
    baseline = {row['id']: row for row in source_rows}
    unknown = set(approved) - set(baseline)
    if unknown:
        raise ValueError(f'Unknown IDs: {sorted(unknown)}')
    if set(approved) - set(sources):
        raise ValueError('Approved IDs missing photo provenance')
    mobile_qa = mobile_qa_by_image()
    public = ROOT / '卡片'
    public.mkdir(exist_ok=True)
    entries = []
    approved_set = set(approved)
    ordered_ids = [row['id'] for row in source_rows if row['id'] in approved_set]
    for ident in ordered_ids:
        row = baseline[ident].copy()
        photo = DELIVERY / '卡片' / f'{ident}.jpg'
        copy = DELIVERY / '卡片' / f'{ident}.txt'
        if not photo.is_file() or not copy.is_file():
            raise FileNotFoundError(f'Missing JPG/TXT pair: {ident}')
        if (ident, sha(photo)) not in mobile_qa:
            raise ValueError(f'{ident}: missing phone readability acceptance for this exact image')
        caption = copy.read_text(encoding='utf-8').strip()
        question, photo_credit = split_caption_and_photo_credit(caption, sources[ident], ident)
        if question != row['caption'].strip():
            if not sources[ident].get('caption_revision_from_v3') or not sources[ident].get('caption_revision_reason'):
                raise ValueError(f'{ident}: caption differs from approved baseline without reviewed revision')
        if question != row['caption'].strip() or photo_credit:
            row['caption'] = caption
        image_sha = sha(photo)
        with Image.open(photo) as im:
            if im.size != (1080, 1080) or im.format != 'JPEG':
                raise ValueError(f'{ident}: wrong image size or format')
            # An identical image was already scanned at publication. The exact
            # current image also has its own phone QA record above.
            if published_sha.get(ident) != image_sha:
                check_qr(im.copy(), ident)
        for source in (photo, copy):
            destination = public / source.name
            if not destination.exists() or sha(destination) != sha(source):
                shutil.copy2(source, destination)
            if sha(destination) != sha(source):
                raise ValueError(f'{ident}: site copy differs from delivery file')
        row['photo'] = sources[ident]['photo_url']
        row['photographer'] = sources[ident]['photographer']
        row['image_sha256'] = image_sha
        entries.append(row)
    (ROOT / '发布总表.json').write_text(json.dumps(entries, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    extras = {p.stem for p in public.glob('*.jpg')} - set(approved)
    if extras:
        raise ValueError(f'Unapproved JPGs in site folder: {sorted(extras)}')
    print(f'Built {len(entries)} approved cards, each with JPG/TXT, QR, and source record.')


if __name__ == '__main__':
    main()
