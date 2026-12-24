"""Default-off single-author prewrite; existing review/release gates stay intact."""
from copy import deepcopy
import validation as v

FLAG = 'originalDraftAhead'
PROFILE = 'single-desktop-author-one-batch-ahead-length-fence-v2'
MAX_BATCH_EPISODES = 4


def enabled(request):
    value = request.get(FLAG, False)
    if type(value) is not bool:
        raise ValueError('originalDraftAhead must be boolean')
    precomputed = request.get('originalDesktopOCR', False)
    automatic = request.get('originalDesktopDenseAuto', False)
    if value and (request.get('kind') != 'original'
                  or request.get('originalDesktopPromptCompact') is not True
                  or type(precomputed) is not bool or type(automatic) is not bool
                  or precomputed == automatic
                  or request.get('originalLeanAuthorBody') is not True
                  or request.get('originalFactDecisions') is not True
                  or any(request.get(key, False) is not False for key in
                         ('originalJointAuthor', 'originalNativeFramePresentation', 'originalSubtitleStripNavigation'))
                  or type(request.get('reviewConcurrency', 1)) is not int
                  or not 2 <= request.get('reviewConcurrency', 1) <= 4):
        raise ValueError('Draft ahead requires explicit compact desktop original with two to four independent reviewers')
    return value


class DraftAheadQueue:
    """One prepared-but-unsubmitted batch, beyond the existing review slots.

    This is a coordinator on the existing author thread, not another executor.
    Drafts remain in the existing per-episode durable candidate/pending journal;
    this transient queue tracks only which batch can be written next.
    """
    def __init__(self, workflow):
        self.w = workflow
        self.batch = ()
        if not workflow._parallel_review_available():
            raise ValueError('Draft ahead requires separately scoped review clients')

    def submitted(self, episode):
        self.batch = tuple(number for number in self.batch if number != episode)

    def _initial_length_pending(self, pending):
        origin = getattr(self.w, '_length_origin', None)
        if not callable(origin):
            return False
        for episode, _, _, future in pending:
            if future.done():
                continue
            saved = self.w.load_pending_body(episode)
            if (saved is None or saved.get('writerSession') != self.w.AUTHOR_SESSION
                    or saved.get('repairSessions') != [] or not saved.get('issues')
                    or saved.get('issues') != v.length_issues(saved.get('body'), self.w.tolerance)
                    or saved.get('feedback') != saved.get('issues')):
                continue
            # The existing focused protocol is the authority for origin. A
            # label alone never permits a same-run patch or a body pass.
            if origin(saved) is not None:
                return True
        return False

    def _wait_for_length_patch(self, pending):
        turn_lock = getattr(self.w.client, '_turn_lock', None)
        if not callable(getattr(self.w, '_length_origin', None)) or turn_lock is None:
            return
        while pending:
            self.w.active()
            while pending and any(row[3].done() for row in pending):
                self.w._collect_review(pending)
            # A focused worker can change its saved repairSessions/result
            # while it still holds the real primary lock. Wait for that lock,
            # too, then proceed while its full factual review remains active.
            if not pending or (not turn_lock.locked() and not self._initial_length_pending(pending)):
                return
            self.w._review_abort.wait(0.05)

    def before_backpressure(self, pending, episode, ledger, restored):
        # Harvest every result already observable as done before spending an
        # author turn. A completed later episode cannot extend approved_prefix
        # through an earlier unapproved gap.
        while pending and any(row[3].done() for row in pending):
            self.w._collect_review(pending)
        current_saved = (restored is not None or self.w.load_pending_body(episode) is not None
                         or self.w.load_candidate(episode) is not None)
        if current_saved:
            # Three domains share one episode coordinator slot. A restored
            # draft at the loop cursor must not hide a later unwritten batch
            # while those domains occupy their three independent clients.
            # Keep this adapter specific to that profile and retain just one
            # prepared-but-unsubmitted batch on the existing primary author.
            if (not getattr(self.w, 'domain_review_enabled', False)
                    or len(pending) < self.w.review_concurrency or self.batch):
                return ledger
            selected = sorted(self.w.input['expectedEpisodes'])
            following = None
            for number in selected[selected.index(episode) + 1:]:
                if (self.w.restored.get(number) is None and self.w.load_pending_body(number) is None
                        and self.w.load_candidate(number) is None):
                    following = number
                    break
            if following is None:
                return ledger
            episode = following
        # This fence also covers the ordinary author path when one review
        # slot is available: opening a new source batch then would race the
        # pending short patch's physical author thread and raise RPC_BUSY.
        self._wait_for_length_patch(pending)
        if len(pending) < self.w.review_concurrency:
            return ledger
        if self.batch:
            raise self.w.joint_runtime.blocked('A prepared draft-ahead batch must be submitted before another author batch')
        batch = self.w.next_batch(episode)
        if (not isinstance(batch, list) or not 1 <= len(batch) <= MAX_BATCH_EPISODES
                or any(type(number) is not int or number not in self.w.input['expectedEpisodes'] for number in batch)
                or batch[0] != episode or sorted(set(batch)) != batch):
            raise self.w.joint_runtime.blocked('Invalid bounded draft-ahead batch')
        self.batch = tuple(batch)
        # The existing identities entry writes one complete lean author batch
        # with its exact source/prefix snapshot, then saves each episode. The
        # primary client, author session and all review protocols are unchanged.
        ledger = self.w.identities([episode], ledger)
        for number in batch:
            candidate = self.w.load_candidate(number)
            saved = self.w.load_pending_body(number)
            if candidate is None and saved is None:
                raise self.w.joint_runtime.blocked('Draft-ahead author returned without durably saving every episode')
        # No checkpoint here claims approval, only the planned batch identity.
        self.w.ctx.checkpoint('draft-ahead-batch-' + self.w.content_binding,
                              {'binding': self.w.content_binding, 'profile': PROFILE,
                               'classification': 'unreviewed_batch', 'episodes': deepcopy(batch)})
        return ledger
