"""Explicit auto-source provider with the existing lossless compact transport.

AutoDesktopOCRWorkflow owns source requests and their lifecycle; the compact
workflow owns canonical prompt projection. Cooperative super preserves both
bindings and uses the same full independent fact/notes release gates.
"""
from original_desktop_dense_auto import AutoDesktopOCRWorkflow
from original_desktop_compact import CompactDesktopOCRRuntime, CompactDesktopOCRWorkflow
import desktop_ocr_source as source
from domain_review import DomainReviewMixin

MAX_PRIMARY_NATIVE_IMAGES = 16


def primary_initial_frames(projected, limit=MAX_PRIMARY_NATIVE_IMAGES):
    """Select original source locations; OCR attributes never establish facts."""
    frames, navigation = projected['frames'], projected['navigation']
    selected = list(source.initial_frames(projected))
    limit = min(limit, MAX_PRIMARY_NATIVE_IMAGES, len(frames))
    if len(selected) > limit:
        raise ValueError('Primary image allowance cannot remove existing initial sources')
    used = {row['file'] for row in selected}
    times = [row['timeSeconds'] for row in frames]

    def add(slot):
        row = frames[slot]
        if len(selected) < limit and row['file'] not in used:
            selected.append(row)
            used.add(row['file'])

    # About eight coverage anchors follow the existing four images. The
    # midpoint comes first even when no OCR was recognized in that region.
    begin, span = times[0], times[-1] - times[0]
    add(len(frames) // 2)
    for fraction in (.25, .75, .125, .375, .625, .875):
        target = begin + span * fraction
        add(min(range(len(frames)), key=lambda slot: (abs(times[slot] - target), slot)))
    points = sorted({row['timeSeconds'] for row in selected})
    if len(points) > 1:
        left, right = max(zip(points, points[1:]), key=lambda pair: (pair[1] - pair[0], -pair[0]))
        add(min(range(len(frames)), key=lambda slot: (abs(times[slot] - (left + right) / 2), slot)))

    # Complete the small remaining allowance across separate time buckets.
    # Exact OCR text changes, blanks, confidence and route are navigation
    # properties; no names, story answers or previous author choices enter.
    text_sets = [{obs['text'].strip() for obs in row['observations'] if obs['text'].strip()}
                 for row in navigation]
    frequent = {}
    for texts in text_sets:
        for text in texts:
            frequent[text] = frequent.get(text, 0) + 1
    repetitive = {text for text, count in frequent.items() if count > len(frames) / 3}
    text_sets = [texts - repetitive for texts in text_sets]

    def score(slot):
        texts = text_sets[slot]
        before = text_sets[slot - 1] if slot else set()
        union = texts | before
        change = 1 - len(texts & before) / len(union) if union else 0
        observations = navigation[slot]['observations']
        uncertain = 1 - min((obs['confidence'] for obs in observations), default=1)
        full_probe = any(obs['route'] == 'full-frame-probe' for obs in observations)
        blank_change = bool(texts) != bool(before)
        distance = min(abs(times[slot] - row['timeSeconds']) for row in selected)
        return change + uncertain + .25 * full_probe + .25 * blank_change, distance, -slot

    remaining = limit - len(selected)
    for bucket in range(remaining):
        candidates = [slot for slot, row in enumerate(frames) if row['file'] not in used
                      and min(remaining - 1, int(slot * remaining / len(frames))) == bucket]
        if candidates:
            add(max(candidates, key=score))
    while len(selected) < limit:
        candidates = [slot for slot, row in enumerate(frames) if row['file'] not in used]
        add(max(candidates, key=score))
    return selected


class Primary16AutoCompactRuntime(CompactDesktopOCRRuntime):
    def source_inputs(self, episodes):
        sources, original_images, original_details = super().source_inputs(episodes)
        initial = {episode: source.initial_frames(self.w.desktop_sources[episode]) for episode in episodes}
        allowances = {episode: len(initial[episode]) for episode in episodes}
        if sum(allowances.values()) > MAX_PRIMARY_NATIVE_IMAGES:
            raise ValueError('Source batch exceeds the existing primary image allowance')
        # One fixed batch allowance, distributed fairly across short episodes.
        available = MAX_PRIMARY_NATIVE_IMAGES - sum(allowances.values())
        while available:
            changed = False
            for episode in episodes:
                if available and allowances[episode] < len(self.w.desktop_sources[episode]['frames']):
                    allowances[episode] += 1
                    available -= 1
                    changed = True
            if not changed:
                break
        images, details = [], {}
        for episode in episodes:
            overview = next(path for path in original_images
                            if original_details[path]['kind'] == 'overview'
                            and original_details[path]['episode'] == episode)
            images.append(overview)
            details[overview] = original_details[overview]
            for frame in primary_initial_frames(self.w.desktop_sources[episode], allowances[episode]):
                images.append(frame['file'])
                details[frame['file']] = {'kind': 'frame', 'episode': episode,
                    'id': frame['evidenceId'], 'timeSeconds': frame['timeSeconds']}
        return sources, images, details


class AutoCompactDesktopOCRWorkflow(DomainReviewMixin, AutoDesktopOCRWorkflow, CompactDesktopOCRWorkflow):
    def __init__(self, context, client):
        super().__init__(context, client)
        self.configure_domain_review()
        self.joint_runtime = Primary16AutoCompactRuntime(self)
