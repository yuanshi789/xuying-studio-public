"""Default-off prose-only author; full original-source review stays mandatory.

The author produces unreviewed three-length prose and untrusted source_notes
(the existing wire field is notes). No artificial empty identity ledger or
per-claim/bodyUses map is made to satisfy the old author protocol.
"""
from copy import deepcopy

from original_decisions_runtime import OriginalDecisionsRuntime, _journal_locked
from original_decisions_workflow import OriginalDecisionsWorkflow
import validation as v
from workflow import WorkflowBlocked

FLAG = 'originalLeanAuthorBody'
PROFILE = 'original-lean-body-author-v1'


class LeanOriginalRuntime(OriginalDecisionsRuntime):
    protocol_version = PROFILE

    def author_schema(self):
        return v.schema('body_batch')

    def author_instructions(self, remaining_frames):
        return ('\n按照模板提取本批每集三档大纲，只返回episode_body_batch。'
            'episode保留真实集号，summary/synopsis/content分别为50/200/500净字，允许±10%。'
            '先确认人物、发话者、旁白与回忆归属，再按起因、行动、结果与结尾转折写正文。'
            '原尺寸画面及带来源字幕是事实依据；ASR同音、旧稿和前文只作检索线索，不据此猜姓名或主体。'
            '只对具体姓名、动作主体或因果缺口定点补证，不逐秒重复扫片。'
            f'本批新增帧总额度4，本回合剩余{remaining_frames}；未确认的具体疑点记入notes(source_notes)，不把猜测写成事实。'
            'notes只写待核线索，不能把预算或处理步骤写成剧情。'
            '不输出identityBatch、decisionLedger、decisions、bodyUses、逐句来源映射或过程报告。'
            '不提前生成核心事件/人物表。字数和格式由程序检查，独立审校随后回查全部原片事实。'
            '程序指出越界时只修授权字段，达到区间即提交，不为凑整数反复润色。')

    def decode_author(self, response, episodes, durations):
        # Validate the complete batch before the first per-episode publication.
        v.conform(response, self.author_schema())
        actual = [raw['episode'] for raw in response['episodes']]
        if actual != episodes:
            raise v.InvalidOutput('简版作者须按本批真实集号完整返回，不能遗漏、重复或重编号')
        for raw in response['episodes']:
            v.body(raw, raw['episode'])
        repairs = v.body_length_repairs(response, self.w.tolerance)
        return {'authorProtocol': PROFILE, 'classification': 'unreviewed_body_batch',
                'bodyBatch': deepcopy(response),
                'lengthStatus': 'requires_length_repair' if repairs else 'lengths_in_range',
                'lengthRepairs': repairs}

    @_journal_locked
    def materialize(self, record, decoded, *, replay=False):
        self.w.active()
        if (decoded.get('authorProtocol') != PROFILE or 'identityBatch' in decoded
                or record.get('protocolVersion') != PROFILE):
            raise WorkflowBlocked('简版正文不能伪装或继承旧作者身份协议')
        if record['state'] != 'validated_unreviewed_batch':
            record['state'] = 'validated_unreviewed_batch'
            record['decodedSha256'] = v.digest(decoded)
            self.save_journal()
        for raw in decoded['bodyBatch']['episodes']:
            episode = raw['episode']
            if replay and (episode in record['invalidatedEpisodes'] or self.has_episode_state(episode)):
                continue
            self.w.active()
            current = v.body(raw, episode)
            issues = v.length_issues(current, self.w.tolerance)
            self.w.save_pending_body(current, writer_session=self.w.AUTHOR_SESSION,
                                     author_notes=raw['notes'], issues=issues)
            if not issues:
                self.w.ctx.checkpoint(self.w.candidate_key(episode), {
                    'classification': 'unreviewed_body', 'binding': self.w.content_binding,
                    'writerSession': self.w.AUTHOR_SESSION, 'authorSession': self.w.AUTHOR_SESSION,
                    'jointResponseSha256': record['rawSha256'], 'candidate': raw, 'sha256': v.digest(raw)})
                self.w.candidates[episode] = raw
                self.w.finish_pending_body(episode)
            self.w._publish_preview(f'第{episode}集阶段稿已保存，等待原片独立复核')


class LeanOriginalWorkflow(OriginalDecisionsWorkflow):
    AUTHOR_SESSION = 'original-lean-author'

    def __init__(self, context, client):
        if (context.request.get(FLAG) is not True or context.request.get('kind') != 'original'
                or context.request.get('originalFactDecisions') is not True
                or context.request.get('originalJointAuthor') is True):
            raise ValueError('简版作者仅支持显式开启的原文FactDecisions任务')
        super().__init__(context, client)
        self.binding = v.digest({'base': self.binding, FLAG: PROFILE})
        self.usage_key = 'usage-' + self.binding
        prior_usage = self.ctx.load_checkpoint(self.usage_key)
        self.usage = prior_usage if isinstance(prior_usage, dict) else {'calls': 0, 'sequence': 0}
        self.content_binding = v.digest({'base': self.content_binding, FLAG: PROFILE})
        import original_direct_author
        if original_direct_author.enabled(self.request):
            profile = original_direct_author.PROFILE
            self.binding = v.digest({'base': self.binding, original_direct_author.FLAG: profile})
            self.content_binding = v.digest({'base': self.content_binding, original_direct_author.FLAG: profile})
            self.usage_key = 'usage-' + self.binding
            self.usage = self.ctx.load_checkpoint(self.usage_key) or {'calls': 0, 'sequence': 0}
        self.joint_runtime = LeanOriginalRuntime(self)

    def restore_identity(self, episode):
        # The lean author creates no factual identity ledger. Independent
        # review still creates/validates the full decisionLedger + seven-domain
        # sourceAudit, body SHA, entity/bodyUses bindings and source references.
        return None
