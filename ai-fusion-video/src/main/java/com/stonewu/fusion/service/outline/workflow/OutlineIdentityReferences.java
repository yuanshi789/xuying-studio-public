package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Segment;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/**
 * 主线程在逐集原稿完成后积累字幕候选和整集视觉阶段对应的人物帧；不读未来集、不解码视频。
 * 两种来源都供后续模型重新核对；姓名对应不把原时点关系变成永久属性。
 */
public final class OutlineIdentityReferences {
    public static final int MAX_NAMES = 64;
    public static final int MAX_REFERENCE_FRAMES = 12;
    private static final int RECENT_VISUAL_FRAMES = 8;
    private static final int STABLE_ROLE_FRAMES = 2;
    private static final int STABLE_POOL_NAMES = 16;
    private static final double TIMESTAMP_ROUNDING_SECONDS = 0.0005;
    private static final Comparator<Selection> SOURCE_ORDER = Comparator.comparingInt(Selection::episode)
            .thenComparingDouble(value -> value.frame().timestampSeconds())
            .thenComparingDouble(value -> value.mention().subtitleStartSeconds())
            .thenComparing(value -> value.mention().candidateName());

    // 存储上限与发送上限分开，后来已对应的人物不能被最早十二个姓名永久挡住。
    private final Map<String, Person> people = new HashMap<>();
    private final Map<String, Integer> firstEligibleEpisodes = new HashMap<>();

    /** 工作窗口使用独立容器快照；人物和画面记录本身不可变，后续登记不会改写已有分支。 */
    public OutlineIdentityReferences copy() {
        OutlineIdentityReferences copy = new OutlineIdentityReferences();
        copy.people.putAll(people);
        copy.firstEligibleEpisodes.putAll(firstEligibleEpisodes);
        return copy;
    }

    public void addCompleted(int episode, JsonNode completedDraft, JsonNode material, List<Frame> availableFrames) {
        requireCompletedEpisode(episode, completedDraft);
        List<Segment> subtitles = subtitles(material);
        List<Frame> frames = orderedFrames(availableFrames);
        Set<String> names = new LinkedHashSet<>();
        for (JsonNode character : completedDraft.path("characters")) {
            JsonNode name = character.path("name");
            if (name.isTextual() && !name.asText().isBlank()) names.add(name.asText().strip());
        }
        Map<String, Matched> matches = matchedFrames(episode, material, frames, names);
        Map<String, Person> updated = new HashMap<>(people);
        for (String name : names) {
            Selection earliest = earliest(episode, name, subtitles, frames);
            Matched matched = matches.get(name);
            Person previous = updated.get(name);
            if (earliest == null && matched == null && previous == null) continue;
            if (earliest != null || matched != null) firstEligibleEpisodes.merge(name, episode, Math::min);
            if (previous != null) {
                if (earliest == null || previous.candidate() != null
                        && SOURCE_ORDER.compare(previous.candidate(), earliest) < 0) earliest = previous.candidate();
                if (matched == null || previous.matched() != null
                        && previous.matched().episode() >= matched.episode()) matched = previous.matched();
            }
            updated.put(name, new Person(name, earliest, matched,
                    previous == null ? episode : Math.min(previous.firstEpisode(), episode),
                    previous == null ? episode : Math.max(previous.lastEpisode(), episode)));
        }
        List<Person> stable = updated.values().stream().sorted(stableOrder()).limit(STABLE_POOL_NAMES).toList();
        Map<String, Person> retained = new LinkedHashMap<>();
        stable.forEach(person -> retained.put(person.name(), person));
        updated.values().stream().sorted(recentOrder()).forEach(person -> {
            if (retained.size() < MAX_NAMES) retained.putIfAbsent(person.name(), person);
        });
        people.clear();
        people.putAll(retained);
    }

    /** 近期视觉对应优先，保留稳定旧角色及原字幕候选；同帧合并，总计最多十二幅。 */
    public List<Reference> referencesBefore(int currentEpisode) {
        requireEpisode(currentEpisode);
        Map<FrameKey, Reference> selected = new LinkedHashMap<>();
        List<Person> recent = people.values().stream().filter(person -> person.firstEpisode() < currentEpisode)
                .sorted(recentOrder()).toList();
        List<Matched> visual = recent.stream().map(Person::matched).filter(value -> value != null && value.episode() < currentEpisode)
                .sorted(Comparator.comparingInt(Matched::episode).reversed()
                        .thenComparing(value -> value.identity().name())).toList();
        for (Matched value : visual) add(selected, reference(value), RECENT_VISUAL_FRAMES);
        int stableLimit = Math.min(MAX_REFERENCE_FRAMES, selected.size() + STABLE_ROLE_FRAMES);
        recent.stream().sorted(stableOrder()).forEach(person -> {
            Reference value = bestReference(person, currentEpisode);
            if (value != null) add(selected, value, stableLimit);
        });
        // 原姓名字幕候选仍保留；优先最近已出现的人物，而非永远固定最早十二名。
        for (Person person : recent) if (person.candidate() != null && person.candidate().episode() < currentEpisode)
            add(selected, reference(person.candidate()), MAX_REFERENCE_FRAMES);
        for (Matched value : visual) add(selected, reference(value), MAX_REFERENCE_FRAMES);
        return selected.values().stream().sorted(Comparator.comparingInt(Reference::sourceEpisode)
                .thenComparingDouble(value -> value.frame().timestampSeconds())).toList();
    }

    /** 包含因内存池或十二帧发送上限未发送的姓名；只计算有实际来源画面的姓名。 */
    public int candidateNamesBefore(int currentEpisode) {
        requireEpisode(currentEpisode);
        return (int) firstEligibleEpisodes.values().stream().filter(episode -> episode < currentEpisode).count();
    }

    int retainedNameCount() { return people.size(); }

    private static Map<String, Matched> matchedFrames(int episode, JsonNode material, List<Frame> frames, Set<String> names) {
        Map<String, Matched> result = new HashMap<>();
        for (JsonNode evidence : material.path("evidence")) {
            if (evidence.path("chunkIndex").asInt(-1) != 0 || !evidence.has("identityAnchors")) continue;
            if (evidence.path("episode").asInt(-1) != episode)
                throw new IllegalArgumentException("人物锚点必须来自当前已完成集");
            // Worker已按本次真正发送的原附件校验；这里再次对照已有Frame注册表，不猜测最近帧。
            OutlineVisualIdentityAnchors.validate(evidence, frames);
            for (JsonNode anchor : evidence.path("identityAnchors")) {
                JsonNode identity = evidence.path("identities").get(anchor.path("identityIndex").asInt());
                String name = identity.path("name").asText().strip();
                if (!names.contains(name)) continue; // 完整审校稿已移除/改名者不能被旧视觉判断重新登记。
                double timestamp = anchor.path("timestampSeconds").asDouble();
                Frame frame = frames.stream().filter(value -> Double.compare(value.timestampSeconds(), timestamp) == 0)
                        .findFirst().orElseThrow(() -> new IllegalArgumentException("人物锚点没有对应已有真实画面"));
                result.put(name, new Matched(episode, frame, new VisualIdentity(name,
                        identity.path("label").asText(), identity.path("basis").asText())));
            }
        }
        return result;
    }

    private static Comparator<Person> stableOrder() {
        return Comparator.comparingInt(Person::firstEpisode).thenComparing(Person::name);
    }

    private static Comparator<Person> recentOrder() {
        return Comparator.comparingInt(Person::lastEpisode).reversed().thenComparing(Person::name);
    }

    private static Reference bestReference(Person person, int currentEpisode) {
        if (person.matched() != null && person.matched().episode() < currentEpisode) return reference(person.matched());
        return person.candidate() != null && person.candidate().episode() < currentEpisode ? reference(person.candidate()) : null;
    }

    private static Reference reference(Selection value) {
        return new Reference(value.episode(), value.frame(), List.of(value.mention()));
    }

    private static Reference reference(Matched value) {
        return new Reference(value.episode(), value.frame(), List.of(), List.of(value.identity()));
    }

    private static void add(Map<FrameKey, Reference> selected, Reference value, int limit) {
        FrameKey key = new FrameKey(value.sourceEpisode(), value.frame().timestampSeconds());
        Reference existing = selected.get(key);
        if (existing == null) {
            if (selected.size() < limit) selected.put(key, value);
            return;
        }
        Set<NameMention> mentions = new LinkedHashSet<>(existing.mentions());
        mentions.addAll(value.mentions());
        Set<VisualIdentity> identities = new LinkedHashSet<>(existing.visualIdentities());
        identities.addAll(value.visualIdentities());
        selected.put(key, new Reference(existing.sourceEpisode(), existing.frame(),
                mentions.stream().sorted(Comparator.comparing(NameMention::candidateName)).toList(),
                identities.stream().sorted(Comparator.comparing(VisualIdentity::name)).toList()));
    }

    private static Selection earliest(int episode, String name, List<Segment> subtitles, List<Frame> frames) {
        Selection earliest = null;
        for (Segment subtitle : subtitles) {
            if (!subtitle.text().contains(name)) continue;
            for (Frame frame : frames) {
                if (frame.timestampSeconds() + TIMESTAMP_ROUNDING_SECONDS < subtitle.start()) continue;
                if (frame.timestampSeconds() >= subtitle.end()) break;
                Selection candidate = new Selection(episode, frame,
                        new NameMention(name, subtitle.start(), subtitle.end(), subtitle.text()));
                if (earliest == null || SOURCE_ORDER.compare(candidate, earliest) < 0) earliest = candidate;
                break;
            }
        }
        return earliest;
    }

    private static List<Segment> subtitles(JsonNode material) {
        if (material == null || !material.path("subtitles").isArray())
            throw new IllegalArgumentException("历史姓名画面对照需要已完成集的字幕时间线");
        List<Segment> result = new ArrayList<>();
        for (JsonNode value : material.path("subtitles")) {
            double start = value.path("start").asDouble(Double.NaN);
            double end = value.path("end").asDouble(Double.NaN);
            if (!value.path("start").isNumber() || !value.path("end").isNumber()
                    || !Double.isFinite(start) || !Double.isFinite(end) || start < 0 || end <= start
                    || !value.path("text").isTextual() || value.path("text").asText().isBlank())
                throw new IllegalArgumentException("历史姓名画面对照的字幕时间窗无效");
            result.add(new Segment(start, end, value.path("text").asText()));
        }
        return List.copyOf(result);
    }

    private static List<Frame> orderedFrames(List<Frame> availableFrames) {
        if (availableFrames == null) throw new IllegalArgumentException("历史姓名画面对照缺少已有帧列表");
        TreeMap<Double, Frame> ordered = new TreeMap<>();
        for (Frame frame : availableFrames) {
            if (frame == null || !Double.isFinite(frame.timestampSeconds()) || frame.timestampSeconds() < 0
                    || frame.data() == null || frame.data().isBlank())
                throw new IllegalArgumentException("历史姓名画面对照需要有效的已有原始画面");
            ordered.putIfAbsent(frame.timestampSeconds(), frame);
        }
        return List.copyOf(ordered.values());
    }

    private static void requireCompletedEpisode(int episode, JsonNode completedDraft) {
        requireEpisode(episode);
        if (completedDraft == null || !completedDraft.path("kind").asText().equals("original")
                || !completedDraft.path("episodes").isArray() || completedDraft.path("episodes").size() != 1
                || !completedDraft.path("episodes").get(0).path("episode").isIntegralNumber()
                || !completedDraft.path("episodes").get(0).path("episode").canConvertToInt()
                || completedDraft.path("episodes").get(0).path("episode").asInt() != episode
                || !completedDraft.path("characters").isArray())
            throw new IllegalArgumentException("历史姓名画面对照仅接收对应集已完成的原稿");
    }

    private static void requireEpisode(int episode) {
        if (episode <= 0) throw new IllegalArgumentException("画面对照的集号必须大于零");
    }

    public record Reference(int sourceEpisode, Frame frame, List<NameMention> mentions, List<VisualIdentity> visualIdentities) {
        public Reference {
            mentions = List.copyOf(mentions);
            visualIdentities = List.copyOf(visualIdentities);
        }
        public Reference(int sourceEpisode, Frame frame, List<NameMention> mentions) {
            this(sourceEpisode, frame, mentions, List.of());
        }
    }

    public record NameMention(String candidateName, double subtitleStartSeconds, double subtitleEndSeconds, String subtitleText) { }
    public record VisualIdentity(String name, String label, String basis) { }

    private record Selection(int episode, Frame frame, NameMention mention) { }
    private record Matched(int episode, Frame frame, VisualIdentity identity) { }
    private record Person(String name, Selection candidate, Matched matched, int firstEpisode, int lastEpisode) { }
    private record FrameKey(int episode, double timestampSeconds) { }
}
