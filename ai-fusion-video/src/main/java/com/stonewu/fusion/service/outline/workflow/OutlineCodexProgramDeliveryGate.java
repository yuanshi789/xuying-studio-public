package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.util.TreeMap;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 一次生成的独立程序门禁：结构、字数与调用来源绑定，不声明剧情准确或模型审核通过。 */
public final class OutlineCodexProgramDeliveryGate {
    private static final Map<String, Integer> TARGETS = Map.of("summary", 50, "synopsis", 200, "content", 500);
    private static final String CURRENT_PROVIDER_ORIGIN = "https://sub2.xlbby.com";
    private static final String LEGACY_PROVIDER_ORIGIN = "https://sub2.jubaohuyuxlb.com";

    /** Validate persisted current or historical provider provenance without rewriting it. */
    private static boolean providerOriginAllowed(String value) {
        return CURRENT_PROVIDER_ORIGIN.equals(value) || LEGACY_PROVIDER_ORIGIN.equals(value);
    }
    private OutlineCodexProgramDeliveryGate() { }

    /** Independent delivery gate for target-only replacement, full sentence/rule audit and core-last. */
    public static JsonNode validateReplacement(OutlineWorkflowDocuments documents, OutlineJob job,
                                                JsonNode request, JsonNode state, List<Integer> expected) {
        check("replacement".equals(job.kind()) && OutlineCodexNativeVideoProfile.isNativeReplacement(request),
                "仅独立替换协议可使用替换交付门禁");
        check("completed".equals(state.path("status").asText()) && bool(state, "quiescent", true),
                "替换执行器未完成或工具未退出");
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(job.payload(), job.kind(), request);
        OutlineCodexNativeVideoProfile.verifyRuntime(request, state);
        check("explicit-rule-union".equals(request.path("replacementTargetScope").asText())
                && bool(request, "useModelForReplacementBody", true)
                && request.path("maxContentRepairRounds").isIntegralNumber()
                && request.path("maxContentRepairRounds").asInt(-1) == 1
                && request.path("tolerancePercent").asInt(-1) == 10,
                "替换请求协议、正文模型或修订上限不匹配");
        JsonNode result = state.path("result"), receipt = state.path("receipt"), input = request.path("input");
        boolean geminiReplacement = geminiReplacement(request);
        check("replacement".equals(result.path("kind").asText())
                && OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE.equals(receipt.path("profile").asText())
                && "canonical-map-then-narrative-v1".equals(receipt.path("planVersion").asText())
                && "codex-v1".equals(receipt.path("engine").asText())
                && (geminiReplacement ? "gemini-native" : "native-http-v1").equals(receipt.path("actualEngine").asText())
                && bool(receipt, "useModelForReplacementBody", true)
                && receipt.path("maxContentRepairRounds").isIntegralNumber()
                && receipt.path("maxContentRepairRounds").asInt(-1) == 1
                && bool(receipt, "programValidationPassed", true) && bool(receipt, "modelReviewPerformed", true)
                && bool(receipt, "factualAccuracyVerified", false) && bool(receipt, "allPresent", true),
                "替换最终收据不完整");
        if (geminiReplacement) check(receipt.path("nativeWorkflowProfile").equals(request.path("nativeWorkflowProfile"))
                && receipt.path("model").equals(request.path("model"))
                && receipt.path("effort").equals(request.path("effort")), "Gemini替换最终模型角色不匹配");
        for (String key : List.of("jobId", "revision", "inputFingerprint"))
            check(receipt.path(key).equals(request.path(key)), "替换交付身份不一致：" + key);
        check(result.path("title").equals(request.path("title"))
                && receipt.path("templateSha256").equals(input.path("template").path("sha256"))
                && receipt.path("rulesSha256").equals(input.path("replacement").path("sha256")),
                "替换来源、模板或剧名绑定不同");
        JsonNode source = input.path("source"), sourceDocument = source.path("document");
        check("generated-outline".equals(source.path("kind").asText())
                && "original".equals(sourceDocument.path("kind").asText())
                && OutlineCodexHashes.json(sourceDocument).equals(source.path("documentSha256").asText())
                && receipt.path("sourceSha256").equals(source.path("documentSha256")), "替换原文内容绑定不同");
        for (String role : List.of("template", "replacement")) {
            JsonNode reference = input.path(role), workbook = receipt.path("inputWorkbooks").path(role);
            check(reference.path("sha256").equals(workbook.path("sha256"))
                    && OutlineCodexHashes.json(reference.path("workbookCanonical")).equals(workbook.path("canonicalSha256").asText()),
                    "替换预览执行工作簿绑定不同：" + role);
        }
        check(receipt.path("inputWorkbooks").size() == 2, "替换工作簿收据含未知来源");
        List<Integer> allowed = replacementEpisodes(input.path("expectedEpisodes"));
        check(allowed.equals(replacementEpisodes(request.path("targetEpisodes")))
                && allowed.equals(replacementEpisodes(receipt.path("allowedEpisodes")))
                && documents.episodeNumbers(sourceDocument).equals(replacementEpisodes(receipt.path("sourceAvailableEpisodes"))),
                "替换授权范围或可用原文不同");
        List<Integer> selected = replacementRuleTargets(input.path("replacement").path("workbookCanonical"), receipt, allowed);
        check(selected.equals(expected) && selected.equals(replacementEpisodes(receipt.path("expectedEpisodes")))
                && receipt.path("targetEpisodes").equals(receipt.path("expectedEpisodes")), "替换结果未按明确规则并集输出");
        check(OutlineCodexHashes.json(result).equals(receipt.path("resultSha256").asText()), "替换成稿绑定不同");
        JsonNode normalized = documents.validateResult(result, expected, "replacement");
        check(normalized.equals(result) && !result.path("events").isEmpty() && !result.path("characters").isEmpty(),
                "替换模板内容或核心表未完整生成");
        JsonNode episodes = result.path("episodes"), validations = receipt.path("programValidations"), audits = receipt.path("compactAudits");
        check(episodes.isArray() && episodes.size() == expected.size() && validations.isArray()
                && validations.size() == expected.size() && audits.isArray() && audits.size() == expected.size()
                && replacementValidationHash(validations, geminiReplacement).equals(receipt.path("programValidationsSha256").asText()),
                "替换分集程序或完整审校收据不完整");
        Set<String> calls = new HashSet<>(), sessions = new HashSet<>();
        Set<Integer> sequences = new HashSet<>();
        int lastSequence = 0;
        JsonNode mapping = receipt.path("mappingCall");
        if (!mapping.isNull()) lastSequence = replacementCall(mapping, "mapping", request, state, calls, sessions, sequences);
        ArrayNode auditedBodies = ((ObjectNode) result).arrayNode();
        LinkedHashSet<String> bodyNotes = new LinkedHashSet<>();
        for (int episode : expected) {
            JsonNode body = uniqueRow(episodes, episode), validation = uniqueRow(validations, episode), audit = uniqueRow(audits, episode);
            check(bool(validation, "programValidationPassed", true) && bool(validation, "modelReviewPerformed", true)
                    && "gpt-with-program-premap-and-complete-compact-audit".equals(validation.path("mode").asText())
                    && OutlineCodexHashes.json(body).equals(validation.path("bodySha256").asText()), "替换分集正文绑定不同");
            ObjectNode sourceBody = replacementSourceBody(sourceDocument, episode);
            check(OutlineCodexHashes.json(sourceBody).equals(validation.path("sourceBodySha256").asText()), "替换原文分集内容绑定不同");
            JsonNode notes = validation.path("notes");
            check(notes.isArray() && OutlineCodexHashes.json(notes).equals(validation.path("notesSha256").asText()), "替换分集备注绑定不同");
            for (JsonNode note : sourceBody.path("notes")) check(containsText(notes, note.asText()), "替换不能删除原文备注");
            ObjectNode audited = ((ObjectNode) body).deepCopy(); audited.set("notes", notes);
            check(OutlineCodexHashes.json(audited).equals(validation.path("auditedBodySha256").asText()), "替换最终审校正文不同");
            auditedBodies.add(audited);
            for (JsonNode note : notes) { check(note.isTextual(), "替换备注不是文本"); bodyNotes.add("第" + episode + "集：" + note.asText()); }
            for (var target : TARGETS.entrySet()) {
                long actual = OutlineWorkflowLengthRepair.count(body.path(target.getKey()).asText());
                check(actual >= OutlineWorkflowLengthRepair.minimum(target.getValue(), 10)
                        && actual <= OutlineWorkflowLengthRepair.maximum(target.getValue(), 10)
                        && validation.path("netCharacters").path(target.getKey()).isIntegralNumber()
                        && validation.path("netCharacters").path(target.getKey()).asLong() == actual, "替换正文净字数凭证不符");
            }
            JsonNode writer = validation.path("writerCall"), firstBody = audit.path("initialBody");
            int wrote = replacementCall(writer, "complex-write", request, state, calls, sessions, sequences);
            check(wrote > lastSequence && firstBody.path("episode").asInt(-1) == episode
                    && OutlineCodexHashes.json(firstBody).equals(audit.path("initialBodySha256").asText())
                    && writer.path("validatedResultSha256").equals(audit.path("initialBodySha256")), "替换初稿调用绑定不同");
            int reviewed = replacementCall(audit.path("audit"), "compact-review", request, state, calls, sessions, sequences);
            check(reviewed > wrote, "替换审校未发生在正文生成后");
            List<String> rules = new ArrayList<>();
            for (JsonNode plan : receipt.path("rulePlans")) if (replacementEpisodes(plan.path("episodes")).contains(episode)) rules.add(replacementRuleId(plan));
            replacementAudit(audit.path("auditResult"), audit.path("auditResultSha256"), audit.path("audit"), firstBody, sourceBody, rules, false);
            int repairs = validation.path("contentRepairCount").asInt(-1);
            check(validation.path("contentRepairCount").isIntegralNumber() && repairs >= 0 && repairs <= 1
                    && audit.path("repairCount").isIntegralNumber() && audit.path("repairCount").asInt(-1) == repairs,
                    "替换正文修订超限或收据不同");
            JsonNode finalWriter = writer, finalAudit = audit.path("audit"), finalReview = audit.path("auditResult");
            if (repairs == 1) {
                int repaired = replacementCall(audit.path("repair"), "complex-repair", request, state, calls, sessions, sequences);
                int rereviewed = replacementCall(audit.path("secondAudit"), "compact-review", request, state, calls, sessions, sequences);
                check(repaired > reviewed && rereviewed > repaired
                        && audit.path("repairedBodySha256").equals(validation.path("auditedBodySha256"))
                        && audit.path("repair").path("validatedResultSha256").equals(validation.path("auditedBodySha256")),
                        "替换一次修订及完整复审绑定不同");
                replacementAudit(audit.path("secondAuditResult"), audit.path("secondAuditResultSha256"), audit.path("secondAudit"), audited, sourceBody, rules, true);
                finalWriter = audit.path("repair"); finalAudit = audit.path("secondAudit"); finalReview = audit.path("secondAuditResult");
                lastSequence = rereviewed;
            } else {
                check(!audit.has("repair") && !audit.has("secondAudit") && firstBody.equals(audited), "替换未修订正文或调用记录不同");
                replacementAudit(finalReview, audit.path("auditResultSha256"), finalAudit, audited, sourceBody, rules, true);
                lastSequence = reviewed;
            }
            check(finalWriter.equals(validation.path("finalWriterCall")) && finalAudit.equals(validation.path("finalAuditCall"))
                    && OutlineCodexHashes.json(finalReview).equals(validation.path("finalAuditResultSha256").asText()), "替换最终生成审核版本不同");
        }
        String bodiesSha = OutlineCodexHashes.json(episodes);
        JsonNode core = receipt.path("coreTables"), coreResult = core.path("coreResult"), coreCall = receipt.path("coreCall");
        check(bodiesSha.equals(receipt.path("bodySetSha256").asText()) && bodiesSha.equals(core.path("bodySetSha256").asText())
                && OutlineCodexHashes.json(auditedBodies).equals(core.path("inputBodiesSha256").asText())
                && core.path("programValidationsSha256").equals(receipt.path("programValidationsSha256"))
                && coreResult.path("events").equals(result.path("events")) && coreResult.path("characters").equals(result.path("characters"))
                && OutlineCodexHashes.json(coreResult).equals(core.path("coreResultSha256").asText())
                && coreCall.path("validatedResultSha256").equals(core.path("coreResultSha256")), "替换核心依赖的最终正文或内容不同");
        check(replacementCall(coreCall, "build-core", request, state, calls, sessions, sequences) > lastSequence,
                "替换核心生成必须最后执行");
        StringBuilder content = new StringBuilder();
        for (JsonNode body : episodes) for (String field : TARGETS.keySet()) content.append(body.path(field).asText());
        for (JsonNode person : result.path("characters")) check(content.indexOf(person.path("name").asText()) >= 0, "替换核心人物未在最终目标正文中出现");
        LinkedHashSet<String> finalNotes = new LinkedHashSet<>();
        for (JsonNode note : coreResult.path("notes")) { check(note.isTextual(), "核心备注不是文本"); finalNotes.add(note.asText()); }
        for (JsonNode note : receipt.path("mappingNotes")) { check(note.isTextual(), "映射备注不是文本"); finalNotes.add(note.asText()); }
        ArrayNode generalNotes = ((ObjectNode) result).arrayNode();
        for (JsonNode note : sourceDocument.path("notes")) if (note.isTextual() && !note.asText().matches("(?s)第\\d+集[:：].*")) generalNotes.add(note);
        check(generalNotes.equals(receipt.path("sourceGeneralNotes")) && OutlineCodexHashes.json(generalNotes).equals(receipt.path("sourceGeneralNotesSha256").asText()), "替换原文全局备注归属不同");
        for (JsonNode note : generalNotes) finalNotes.add(note.asText());
        finalNotes.addAll(bodyNotes);
        ArrayNode combined = ((ObjectNode) result).arrayNode(); finalNotes.forEach(combined::add);
        check(combined.equals(result.path("notes")), "替换最终备注被删除或混入内容");
        return normalized;
    }

    private static List<Integer> replacementEpisodes(JsonNode values) {
        check(values.isArray() && !values.isEmpty(), "替换集号必须非空数组");
        TreeSet<Integer> seen = new TreeSet<>();
        ArrayList<Integer> ordered = new ArrayList<>();
        for (JsonNode value : values) {
            check(value.isIntegralNumber() && value.asInt(-1) > 0 && seen.add(value.asInt()), "替换集号无效或重复");
            ordered.add(value.asInt());
        }
        check(ordered.equals(List.copyOf(seen)), "替换集号未递增排序");
        return ordered;
    }

    private static String replacementRuleId(JsonNode rule) {
        ObjectNode identity = ((ObjectNode) rule).objectNode().put("sheet", rule.path("sheet_name").asText());
        identity.set("row", rule.path("row_number"));
        return "r-" + OutlineCodexHashes.json(identity).substring(0, 16);
    }

    private static List<Integer> replacementRuleTargets(JsonNode canonical, JsonNode receipt, List<Integer> allowed) {
        check("canonical-xlsx-v1".equals(canonical.path("version").asText())
                && canonical.path("sourceSha256").equals(receipt.path("rulesSha256")), "替换canonical来源无效");
        for (String field : List.of("originalRuleRows", "rulePlans", "mappingClassifications", "mappingNotes"))
            check(receipt.path(field).isArray() && OutlineCodexHashes.json(receipt.path(field)).equals(receipt.path(field + "Sha256").asText()), "替换规则或分类绑定不同：" + field);
        Map<String, String> actual = new LinkedHashMap<>();
        for (JsonNode sheet : canonical.path("sheets")) for (JsonNode row : sheet.path("rows")) {
            String name = sheet.path("name").asText(), first = row.path("cells").path(0).asText().strip();
            if ("note".equals(row.path("rowRoleHint").asText()) || name.toLowerCase(Locale.ROOT).matches(".*(备注|说明|note).*")
                    || Set.of("备注", "说明", "填写说明").contains(first)) continue;
            List<String> cells = new ArrayList<>();
            for (int i = 0; i < row.path("cells").size(); i++) if (!"note".equals(row.path("cellRoleHints").path(i).asText())) cells.add(row.path("cells").path(i).asText().strip());
            String text = String.join(" | ", cells);
            if (!text.isEmpty()) actual.put(name + "#" + row.path("rowNumber").asInt(), text);
        }
        Map<String, JsonNode> originals = new LinkedHashMap<>();
        for (JsonNode original : receipt.path("originalRuleRows")) {
            String key = original.path("sheet_name").asText() + "#" + original.path("row_number").asInt();
            check(actual.containsKey(key) && actual.get(key).equals(original.path("text").asText()) && !originals.containsKey(replacementRuleId(original)), "替换原始规则文本与实际工作簿不同");
            originals.put(replacementRuleId(original), original);
        }
        check(originals.size() == actual.size(), "替换规则遗漏实际非备注表格行");
        TreeSet<Integer> targets = new TreeSet<>(); Set<String> covered = new HashSet<>();
        Pattern scope = Pattern.compile("第?\\s*(\\d{1,4})(?:\\s*[-至~—]\\s*(\\d{1,4}))?\\s*集");
        for (JsonNode plan : receipt.path("rulePlans")) {
            String id = replacementRuleId(plan); JsonNode original = originals.get(id);
            check(original != null && covered.add(id) && original.path("text").equals(plan.path("text"))
                    && bool(plan, "explicit_scope", true) && "clear".equals(plan.path("confidence").asText()), "替换可执行规则无原表明确来源");
            TreeSet<Integer> explicit = new TreeSet<>(); Matcher match = scope.matcher(original.path("text").asText());
            while (match.find()) {
                int start = Integer.parseInt(match.group(1)), end = match.group(2) == null ? start : Integer.parseInt(match.group(2));
                check(start > 0 && end >= start && end - start <= 500, "替换规则集号范围无效");
                for (int number = start; number <= end; number++) explicit.add(number);
            }
            List<Integer> episodes = replacementEpisodes(plan.path("episodes"));
            check(!explicit.isEmpty() && episodes.equals(List.copyOf(explicit)) && episodes.stream().allMatch(allowed::contains), "替换模型扩展或缩小原表明确范围");
            String kind = plan.path("kind").asText();
            check(Set.of("name", "place", "complex").contains(kind), "替换规则种类无效");
            if ("complex".equals(kind)) check(original.path("text").equals(plan.path("change")), "替换复杂规则被模型改写");
            else check(!plan.path("source").asText().isBlank() && !plan.path("target").asText().isBlank()
                    && original.path("text").asText().contains(plan.path("source").asText())
                    && original.path("text").asText().contains(plan.path("target").asText()), "姓名地点映射无原表依据");
            if (Set.of("name", "place").contains(original.path("kind").asText()) && "clear".equals(original.path("confidence").asText()))
                for (String field : List.of("kind", "source", "target")) check(original.path(field).equals(plan.path(field)), "已明确姓名地点映射被删除或改写");
            targets.addAll(episodes);
        }
        for (JsonNode classification : receipt.path("mappingClassifications")) {
            String id = classification.path("id").asText(); JsonNode original = originals.get(id);
            check(original != null && covered.add(id) && Set.of("header", "title", "note").contains(classification.path("type").asText())
                    && !(Set.of("name", "place").contains(original.path("kind").asText()) && "clear".equals(original.path("confidence").asText())), "替换分类遗漏或删除明确规则");
        }
        check(covered.equals(originals.keySet()) && !targets.isEmpty(), "替换规则未完整分类或无实际目标");
        return List.copyOf(targets);
    }

    private static ObjectNode replacementSourceBody(JsonNode sourceDocument, int episode) {
        JsonNode original = uniqueRow(sourceDocument.path("episodes"), episode);
        ObjectNode body = ((ObjectNode) sourceDocument).objectNode();
        body.set("episode", original.path("episode"));
        for (String field : List.of("summary", "synopsis", "content")) body.put(field, original.path(field).asText().strip());
        ArrayNode notes = original.has("notes") ? ((ArrayNode) original.path("notes")).deepCopy() : body.arrayNode();
        Pattern prefix = Pattern.compile("(?s)第(\\d+)集[:：](.*)");
        for (JsonNode note : sourceDocument.path("notes")) if (note.isTextual()) {
            Matcher match = prefix.matcher(note.asText());
            if (match.matches() && Integer.parseInt(match.group(1)) == episode && !containsText(notes, match.group(2))) notes.add(match.group(2));
        }
        body.set("notes", notes);
        return body;
    }

    private static JsonNode uniqueRow(JsonNode array, int episode) {
        JsonNode found = null;
        for (JsonNode value : array) if (value.path("episode").asInt(-1) == episode) {
            check(found == null, "替换分集收据重复"); found = value;
        }
        check(found != null, "替换分集收据缺失"); return found;
    }

    private static boolean containsText(JsonNode values, String text) {
        for (JsonNode value : values) if (value.isTextual() && value.asText().equals(text)) return true;
        return false;
    }

    private static Set<String> replacementSentenceIds(JsonNode body, boolean source) {
        Set<String> ids = new LinkedHashSet<>(); int episode = body.path("episode").asInt();
        for (String field : List.of("summary", "synopsis", "content")) {
            int number = 0;
            for (String sentence : body.path(field).asText().split("(?<=[。！？；\\n])")) if (!sentence.strip().isEmpty())
                ids.add((source ? "source-" : "") + "e" + episode + "-" + field + "-" + (++number));
        }
        return ids;
    }

    private static void replacementAudit(JsonNode review, JsonNode hash, JsonNode call, JsonNode body,
                                          JsonNode source, List<String> rules, boolean passed) {
        check(review.isObject() && OutlineCodexHashes.json(review).equals(hash.asText())
                && call.path("resultSha256").equals(hash) && call.path("validatedResultSha256").equals(hash)
                && review.path("checks").isArray() && review.path("ruleChecks").isArray(), "替换完整审校结果绑定不同");
        Set<String> sentences = replacementSentenceIds(body, false), evidence = replacementSentenceIds(source, true);
        evidence.addAll(rules); Set<String> checked = new HashSet<>(), checkedRules = new HashSet<>();
        for (JsonNode item : review.path("checks")) {
            check(sentences.contains(item.path("sentenceId").asText()) && checked.add(item.path("sentenceId").asText())
                    && item.path("evidenceIds").isArray() && !item.path("evidenceIds").isEmpty(), "替换审校未逐句覆盖或无来源");
            for (JsonNode id : item.path("evidenceIds")) check(id.isTextual() && evidence.contains(id.asText()), "替换审校引用未知来源");
            replacementIssue(item, passed);
        }
        for (JsonNode item : review.path("ruleChecks")) {
            check(rules.contains(item.path("ruleId").asText()) && checkedRules.add(item.path("ruleId").asText()), "替换审校规则重复或越界");
            replacementIssue(item, passed);
        }
        check(checked.equals(sentences) && checkedRules.equals(new HashSet<>(rules)), "替换审校遗漏正文句子或规则");
    }

    private static void replacementIssue(JsonNode item, boolean passed) {
        String status = item.path("status").asText();
        check(item.path("specificIssue").isTextual() && (("supported".equals(status) && item.path("specificIssue").asText().isEmpty())
                || (!passed && "needs_revision".equals(status) && !item.path("specificIssue").asText().isBlank())), "替换审校仍有问题或缺具体修订项");
    }

    private static int replacementCall(JsonNode call, String role, JsonNode request, JsonNode state,
                                         Set<String> calls, Set<String> sessions, Set<Integer> sequences) {
        boolean gemini = geminiReplacement(request);
        check(call.isObject() && role.equals(call.path("role").asText())
                && (gemini ? "gemini-3.8-flash-high" : "gpt-6.1-sol").equals(call.path("model").asText())
                && (gemini ? "provider_default" : "ultra").equals(call.path("requestedEffort").asText())
                && (gemini ? "provider_default" : "max").equals(call.path("effectiveEffort").asText())
                && (gemini ? "gemini-native-text" : "chat-completions-direct").equals(call.path("transport").asText())
                && (gemini ? "STOP" : "stop").equals(call.path("finishReason").asText())
                && (!gemini || sha(call, "nativeTextReceiptSha256"))
                && bool(call, "completedResponseParsed", true) && bool(call, "quiescent", true)
                && call.path("httpRequests").isIntegralNumber() && call.path("httpRequests").asInt(-1) == 1
                && !call.path("session").asText().isBlank() && sessions.add(call.path("session").asText())
                && !call.path("callId").asText().isBlank() && calls.add(call.path("callId").asText())
                && call.path("executionId").equals(state.path("executionId")) && !call.path("executionId").asText().isBlank()
                && sha(call, "requestHash") && sha(call, "resultSha256") && sha(call, "validatedResultSha256")
                && duration(call, "durationSeconds") && duration(call, "ownedStageSeconds")
                && call.path("callSequence").isIntegralNumber() && call.path("callSequence").asInt(-1) > 0
                && sequences.add(call.path("callSequence").asInt()), "替换真实完整模型调用收据无效");
        JsonNode gateway = call.path("gatewayConfiguration");
        check("outline-execution-config-v1".equals(gateway.path("schema").asText())
                && gateway.path("model").equals(call.path("model")) && gateway.path("effectiveEffort").equals(call.path("effectiveEffort"))
                && (gemini ? "gemini-generate-content" : "chat-completions").equals(gateway.path("transport").asText())
                && gateway.path("networkRoute").equals(request.path("nativeGatewayTransportRoute"))
                && providerOriginAllowed(gateway.path("providerOrigin").asText())
                && (gemini ? "/v1beta/models/gemini-3.8-flash-high:generateContent" : "/v1/chat/completions").equals(gateway.path("endpoint").asText())
                && bool(gateway, "gatewayConfigurationObserved", true) && bool(gateway, "providerExecutionVerified", false),
                "替换网关实际模型角色与冻结请求不同");
        return call.path("callSequence").asInt();
    }

    private static boolean geminiReplacement(JsonNode request) {
        return OutlineCodexNativeVideoProfile.REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE.equals(
                request.path(OutlineCodexNativeVideoProfile.REQUEST_FIELD).asText());
    }

    /** Match the runner's JSON number representation, including small fractional seconds. */
    static String pythonCompatibleHash(JsonNode value) {
        StringBuilder output = new StringBuilder(); pythonCanonical(value, output);
        return OutlineCodexHashes.bytes(output.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static void pythonCanonical(JsonNode value, StringBuilder output) {
        if (value.isObject()) {
            TreeMap<String, JsonNode> sorted = new TreeMap<>();
            value.fields().forEachRemaining(entry -> sorted.put(entry.getKey(), entry.getValue()));
            output.append('{'); boolean first = true;
            for (var entry : sorted.entrySet()) {
                if (!first) output.append(','); first = false;
                output.append(((ObjectNode) value).textNode(entry.getKey())).append(':');
                pythonCanonical(entry.getValue(), output);
            }
            output.append('}');
        } else if (value.isArray()) {
            output.append('['); boolean first = true;
            for (JsonNode child : value) {
                if (!first) output.append(','); first = false; pythonCanonical(child, output);
            }
            output.append(']');
        } else if (value.isFloatingPointNumber()) {
            double number = value.asDouble();
            check(Double.isFinite(number), "来源计时数值不是有限JSON数值");
            double magnitude = Math.abs(number);
            if (number == 0) { output.append(Double.doubleToRawLongBits(number) < 0 ? "-0.0" : "0.0"); return; }
            String shortest = Double.toString(number);
            if (magnitude >= 0.0001 && magnitude < 1.0e16) {
                String plain = new BigDecimal(shortest).stripTrailingZeros().toPlainString();
                output.append(plain); if (!plain.contains(".")) output.append(".0");
            } else {
                int split = shortest.indexOf('E');
                if (split < 0) split = shortest.indexOf('e');
                if (split < 0) { output.append(shortest); return; }
                String mantissa = shortest.substring(0, split);
                if (mantissa.endsWith(".0")) mantissa = mantissa.substring(0, mantissa.length() - 2);
                int exponent = Integer.parseInt(shortest.substring(split + 1));
                output.append(mantissa).append('e').append(exponent < 0 ? '-' : '+');
                if (Math.abs(exponent) < 10) output.append('0');
                output.append(Math.abs(exponent));
            }
        } else output.append(value);
    }

    private static String replacementValidationHash(JsonNode validations, boolean gemini) {
        return gemini ? pythonCompatibleHash(validations) : OutlineCodexHashes.json(validations);
    }

    public static JsonNode validate(OutlineWorkflowDocuments documents, OutlineJob job, JsonNode request,
                                    JsonNode state, List<Integer> expected) {
        check("original".equals(job.kind()) && (OutlineCodexNativeVideoProfile.isOnePass(request)
                || OutlineCodexNativeVideoProfile.isEvidenceFlow(request)), "仅新原文证据流协议可使用程序门禁");
        check("completed".equals(state.path("status").asText()) && bool(state, "quiescent", true), "执行器未完成或工具未退出");
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(job.payload(), job.kind(), request);
        OutlineCodexNativeVideoProfile.verifyRuntime(request, state);
        JsonNode result = state.path("result"), receipt = state.path("receipt");
        programOnly(receipt);
        check(bool(receipt, "passed", false) && bool(receipt, "originalNativeOnePass", true), "旧审核凭证不得用于一次生成");
        check(receipt.path("bodyPasses").isArray() && receipt.path("bodyPasses").isEmpty(), "一次生成不得伪造正文审核通过");
        for (String key : List.of("jobId", "revision", "inputFingerprint", "model", "effort", "configVersion"))
            check(receipt.path(key).equals(request.path(key)), "交付身份不一致：" + key);
        String profile = request.path("nativeWorkflowProfile").asText();
        boolean evidenceFlow = OutlineCodexNativeVideoProfile.isEvidenceFlow(request);
        check("codex-v1".equals(receipt.path("engine").asText())
                && profile.equals(receipt.path("mediaMode").asText()), "执行协议凭证无效");
        check(receipt.path("templateSha256").equals(request.path("input").path("template").path("sha256")), "模板绑定不同");
        check(receipt.path("expectedEpisodes").isArray()
                && OutlineWorkflowApplication.integerList(receipt.path("expectedEpisodes")).equals(expected), "选集范围不同");
        check(result.path("title").equals(request.path("title")), "剧名不同");
        JsonNode normalized = documents.validateResult(result, expected, "original");
        check(normalized.equals(result) && !result.path("events").isEmpty() && !result.path("characters").isEmpty(), "模板内容或核心表未完整生成");
        check(OutlineCodexHashes.json(result).equals(receipt.path("resultSha256").asText()), "成稿绑定不同");
        JsonNode validations = receipt.path("programValidations");
        check(validations.isArray() && validations.size() == expected.size()
                && OutlineCodexHashes.json(validations).equals(receipt.path("programValidationsSha256").asText()), "分集程序凭证不完整");
        if (evidenceFlow) check("bounded-original-media-risk-check-v1".equals(receipt.path("sourceRiskChecksProfile").asText())
                && receipt.path("sourceRiskChecks").isObject() && receipt.path("sourceRiskChecks").size() == expected.size(),
                "高风险原片抽样收据范围或协议不完整");
        Set<Integer> seen = new HashSet<>();
        Set<String> sourceCalls = new HashSet<>(), writerCalls = new HashSet<>();
        long localFrames = evidenceFlow ? evidenceReceipt(request, receipt, expected, sourceCalls) : 0;
        LinkedHashSet<String> bodyNotes = new LinkedHashSet<>();
        int tolerance = job.payload().path("tolerancePercent").asInt(10);
        for (JsonNode validation : validations) {
            programOnly(validation);
            int episode = validation.path("episode").asInt(-1);
            check(expected.contains(episode) && seen.add(episode), "分集程序凭证集数重复或越界");
            JsonNode body = row(result.path("episodes"), episode);
            JsonNode video = row(request.path("input").path("videos"), episode);
            check(body != null && video != null && OutlineCodexHashes.json(body).equals(validation.path("bodySha256").asText())
                    && video.path("sha256").equals(validation.path("videoSha256")), "正文或原视频绑定不同");
            for (var target : TARGETS.entrySet()) {
                long actual = OutlineWorkflowLengthRepair.count(body.path(target.getKey()).asText());
                check(actual >= OutlineWorkflowLengthRepair.minimum(target.getValue(), tolerance)
                        && actual <= OutlineWorkflowLengthRepair.maximum(target.getValue(), tolerance), "分集正文净字数不达标");
                check(validation.path("counts").path(target.getKey()).isIntegralNumber()
                        && validation.path("counts").path(target.getKey()).asLong() == actual, "分集净字数凭证不符");
            }
            JsonNode source = validation.path("sourceVideoReadCall");
            sourceCall(source, video, episode, request, sourceCalls);
            if (evidenceFlow) sourceSession(source, "onepass-read-video-" + episode);
            if (evidenceFlow) localFrames += source.path("localFramesExtracted").asLong();
            check(source.path("resultSHA256").equals(validation.path("sourceObservationSha256")), "原片观察调用绑定无效");
            if (evidenceFlow) {
                check(validation.path("workflowPlanVersion").equals(request.path("workflowPlanVersion"))
                        && sha(validation, "sourceEvidenceSha256") && sha(validation, "relatedContextSha256")
                        && validation.has("sourceSupplementCall"), "分集证据与关联上下文绑定不完整");
                JsonNode supplement = validation.path("sourceSupplementCall");
                int count = receipt.path("sourceSupplementCounts").path(Integer.toString(episode)).asInt(-1);
                check((count == 0 && supplement.isNull()) || (count == 1 && supplement.isObject()), "有限补证次数与真实调用不一致");
                if (count == 1) {
                    check(hasSuccessfulSupplementCall(receipt.path("sourceSupplementAttempts").path(Integer.toString(episode)), supplement),
                            "最终补证调用未绑定补证尝试中的真实调用");
                    // Every real attempt was checked above, including the
                    // final one. Its frame count is already in localFrames.
                }
                sourceRiskChecks(validation, receipt.path("sourceRiskChecks").path(Integer.toString(episode)), source,
                        supplement, video, episode, request);
            }
            writer(validation.path("writerCall"), validation.path("writerResultSha256"), request, writerCalls);
            check(validation.path("notes").isArray() && OutlineCodexHashes.json(validation.path("notes"))
                    .equals(validation.path("notesSha256").asText()), "备注绑定不同");
            for (JsonNode note : validation.path("notes")) {
                check(note.isTextual(), "备注不是文本");
                bodyNotes.add("第" + episode + "集：" + note.asText());
            }
        }
        if (evidenceFlow) check(localFrames == receipt.path("localFramesExtracted").asLong(-1),
                "本地媒体画面数量与实际来源调用不同");
        JsonNode core = receipt.path("coreTables");
        programOnly(core);
        String bodySetSha = OutlineCodexHashes.json(result.path("episodes"));
        check(bodySetSha.equals(receipt.path("bodySetSha256").asText()) && bodySetSha.equals(core.path("bodySetSha256").asText())
                && core.path("programValidationsSha256").equals(receipt.path("programValidationsSha256")), "核心依赖的正文版本不同");
        ArrayNode notes = ((ObjectNode) result).arrayNode();
        bodyNotes.forEach(notes::add);
        check(OutlineCodexHashes.json(notes).equals(core.path("notesSha256").asText()) && core.path("coreNotes").isArray(), "核心输入备注不完整");
        ObjectNode coreResult = ((ObjectNode) result).objectNode();
        coreResult.set("events", result.path("events")); coreResult.set("characters", result.path("characters"));
        coreResult.set("notes", core.path("coreNotes"));
        check(OutlineCodexHashes.json(coreResult).equals(core.path("coreSha256").asText()), "核心生成内容绑定不同");
        LinkedHashSet<String> finalNotes = new LinkedHashSet<>(bodyNotes);
        for (JsonNode note : core.path("coreNotes")) {
            check(note.isTextual(), "核心备注不是文本"); finalNotes.add(note.asText());
        }
        ArrayNode combined = ((ObjectNode) result).arrayNode(); finalNotes.forEach(combined::add);
        check(combined.equals(result.path("notes")), "最终备注被删除或混入内容");
        writer(core.path("writerCall"), core.path("writerResultSha256"), request, writerCalls);
        return normalized;
    }

    private static void sourceRiskChecks(JsonNode validation, JsonNode published, JsonNode primary,
                                         JsonNode supplement, JsonNode video, int episode, JsonNode request) {
        JsonNode risk = validation.path("sourceRiskChecks");
        check(risk.isObject() && risk.equals(published)
                && "bounded-original-media-risk-check-v1".equals(risk.path("profile").asText())
                && risk.path("episode").isIntegralNumber() && risk.path("episode").asInt(-1) == episode
                && risk.path("fullRawSha256").equals(validation.path("sourceObservationSha256"))
                && risk.path("fullRawSha256").equals(primary.path("resultSHA256"))
                && sha(risk, "contractSha256") && sha(risk, "riskSetSha256")
                && bool(risk, "programPass", true) && bool(risk, "factPass", false)
                && bool(risk, "modelReviewPerformed", false) && bool(risk, "completeVideoRead", false)
                && bool(risk, "sourceSupplementOnly", true)
                && risk.path("additionalModelCalls").isIntegralNumber() && risk.path("additionalModelCalls").asInt(-1) == 0,
                "高风险原片抽样身份、原结果或程序声明不同");
        int count = risk.path("declaredRiskCount").asInt(-1);
        JsonNode declared = risk.path("declaredRisks"), checks = risk.path("checks"), ranges = risk.path("sampleRanges");
        check(risk.path("declaredRiskCount").isIntegralNumber() && count >= 0 && count <= 3
                && declared.isArray() && declared.size() == count && checks.isArray() && checks.size() == count
                && ranges.isArray() && ranges.size() == count && bool(risk, "samplePerformed", count > 0)
                && (count == 0 ? "no-declared-risk-sample" : "bounded-declared-risk-sample-only").equals(risk.path("coverage").asText()),
                "高风险抽样次数、范围或覆盖声明不同");
        ArrayNode initial = ((ObjectNode) risk).arrayNode();
        Set<String> declaredIds = new HashSet<>(), checkedIds = new HashSet<>(), rangeIds = new HashSet<>();
        for (JsonNode row : declared) {
            check(row.isObject() && !row.path("id").asText().isBlank() && declaredIds.add(row.path("id").asText()),
                    "高风险原片目录编号为空或重复");
            ObjectNode raw = ((ObjectNode) row).deepCopy(); raw.remove(List.of("before", "primaryMediaReferences")); initial.add(raw);
        }
        check(OutlineCodexHashes.json(initial).equals(risk.path("riskSetSha256").asText()), "高风险目录哈希未绑定首读目录");
        if (count == 0) return;
        check(supplement.isObject() && risk.path("unresolvedRiskIds").isArray() && risk.path("unresolvedRiskIds").isEmpty()
                && risk.path("resultFactsSha256").equals(validation.path("sourceEvidenceSha256")), "高风险仍未解决或最终来源事实不同");
        for (JsonNode range : ranges) {
            check(declaredIds.contains(range.path("riskId").asText()) && rangeIds.add(range.path("riskId").asText()), "高风险抽样窗口编号重复或未知");
            JsonNode row = riskRow(declared, "id", range.path("riskId").asText());
            check(row.path("start").equals(range.path("start")) && row.path("end").equals(range.path("end")), "高风险抽样窗口与首读不同");
        }
        for (JsonNode item : checks) {
            String id = item.path("riskId").asText(); JsonNode row = riskRow(declared, "id", id);
            check(row != null && checkedIds.add(id) && Set.of("name", "death", "harm", "cause", "bilingual").contains(item.path("kind").asText())
                    && item.path("kind").equals(row.path("kind")) && item.path("targetKind").equals(row.path("targetKind"))
                    && item.path("targetId").equals(row.path("targetId")) && Set.of("person", "event").contains(item.path("targetKind").asText())
                    && !item.path("targetId").asText().isBlank()
                    && item.path("window").path("start").equals(row.path("start")) && item.path("window").path("end").equals(row.path("end"))
                    && item.path("sourceCallId").equals(supplement.path("callId"))
                    && item.path("sourceRequestSHA256").equals(supplement.path("requestSHA256"))
                    && item.path("sourceResponseSHA256").equals(supplement.path("responseSHA256"))
                    && "source_model_patch".equals(item.path("performedBy").asText()), "高风险结果未绑定同目标、窗口与真实补证调用");
            String status = item.path("status").asText();
            check(Set.of("confirmed", "corrected").contains(status) && item.path("before").isObject() && item.path("after").isObject()
                    && item.path("changes").isObject() && ("corrected".equals(status) == !item.path("changes").isEmpty()), "高风险仍未解决或修改声明不同");
            Set<String> fields = new HashSet<>();
            check(row.path("fields").isArray() && !row.path("fields").isEmpty(), "高风险授权字段缺失");
            for (JsonNode field : row.path("fields")) check(field.isTextual() && fields.add(field.asText()), "高风险授权字段重复");
            check(item.path("before").size() == fields.size() && item.path("after").size() == fields.size(), "高风险修改前后字段集合不同");
            for (String field : fields) check(item.path("before").has(field) && item.path("after").has(field)
                    && item.path("after").path(field).equals(item.path("changes").has(field)
                    ? item.path("changes").path(field) : item.path("before").path(field)), "高风险修改前后值与授权补丁不同");
            item.path("changes").fieldNames().forEachRemaining(field -> check(fields.contains(field), "高风险修改了未授权字段"));
            check(item.path("newEvidenceIds").isArray(), "高风险来源新证据编号缺失");
            JsonNode media = item.path("mediaReferences");
            if (OutlineCodexNativeVideoProfile.isGeminiIdFlow(request)) {
                nativeVideoRiskReferences(media, supplement, video, episode, item.path("window"));
                continue;
            }
            if (OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE.equals(request.path("nativeWorkflowProfile").asText()))
                check(media.isObject() && media.size() == 2 && media.has("frames") && media.has("asrSegments"),
                        "GPT高风险来源只能引用本次原画面和ASR片段");
            check(media.path("frames").isArray() && !media.path("frames").isEmpty() && media.path("asrSegments").isArray(),
                    "高风险抽样缺本次原画面，不能用模型证据或ASR自证");
            Set<String> mediaIds = new HashSet<>();
            for (JsonNode frame : media.path("frames")) {
                JsonNode actual = riskRow(supplement.path("sourceFrames"), "id", frame.path("id").asText());
                check(actual != null && actual.equals(frame) && mediaIds.add("frame:" + frame.path("id").asText())
                        && frame.path("episode").asInt(-1) == episode && frame.path("videoSha256").equals(video.path("sha256"))
                        && sha(frame, "sha256") && sha(frame, "sourceFrameSHA256")
                        && within(frame.path("timeSeconds"), frame.path("timeSeconds"), item.path("window")), "高风险原画面引用与真实素材或窗口不同");
            }
            for (JsonNode segment : media.path("asrSegments")) {
                JsonNode actual = riskRow(supplement.path("subtitleSegments"), "id", segment.path("id").asText());
                JsonNode sourceFile = riskRow(supplement.path("subtitleSources"), "path", segment.path("file").asText());
                check(actual != null && sourceFile != null && mediaIds.add("asr:" + segment.path("id").asText())
                        && actual.path("start").equals(segment.path("start")) && actual.path("end").equals(segment.path("end"))
                        && actual.path("text").equals(segment.path("text")) && sha(segment, "fileSHA256")
                        && segment.path("fileSHA256").equals(sourceFile.path("sha256"))
                        && segment.path("videoSHA256").equals(video.path("sha256"))
                        && segment.path("episode").asInt(-1) == episode && segment.path("profile").equals(sourceFile.path("profile"))
                        && segment.path("segmentIndex").isIntegralNumber() && segment.path("segmentIndex").asInt(-1) >= 0
                        && within(segment.path("start"), segment.path("end"), item.path("window")), "高风险ASR引用与真实原文件、原话或窗口不同");
            }
        }
        check(checkedIds.equals(declaredIds) && rangeIds.equals(declaredIds), "高风险抽样结果遗漏声明的目标");
    }

    private static void nativeVideoRiskReferences(JsonNode media, JsonNode call, JsonNode video, int episode, JsonNode window) {
        JsonNode observations = media.path("videoObservations"), actual = call.path("sourceVideoObservations");
        check(observations.isArray() && !observations.isEmpty() && actual.isArray()
                && !media.has("frames") && !media.has("asrSegments") && !media.has("frameIds") && !media.has("subtitleIds")
                && bool(call, "completeVideoSubmitted", true) && bool(call, "completeVideoRead", false)
                && "prompt_only".equals(call.path("windowSelection").asText())
                && bool(call, "providerWindowVerified", false), "Gemini风险来源必须是本次完整原视频的未独审观察");
        Set<String> seen = new HashSet<>();
        boolean visual = false;
        for (JsonNode observation : observations) {
            boolean found = false;
            for (JsonNode source : actual) if (source.equals(observation)) found = true;
            String channel = observation.path("channel").asText();
            check(found && seen.add(OutlineCodexHashes.json(observation))
                    && Set.of("visual", "subtitle", "speech").contains(channel)
                    && observation.path("text").isTextual() && observation.path("observation").isTextual()
                    && !observation.path("observation").asText().isBlank()
                    && (channel.equals("visual") || !observation.path("text").asText().isBlank())
                    && observation.path("episode").isIntegralNumber() && observation.path("episode").asInt(-1) == episode
                    && observation.path("videoSHA256").equals(video.path("sha256"))
                    && observation.path("callId").equals(call.path("callId"))
                    && observation.path("requestSHA256").equals(call.path("requestSHA256"))
                    && observation.path("responseSHA256").equals(call.path("responseSHA256"))
                    && observation.path("resultSHA256").equals(call.path("resultSHA256"))
                    && "unreviewed_native_video_observation".equals(observation.path("classification").asText())
                    && bool(observation, "factPass", false)
                    && !observation.has("frameIds") && !observation.has("subtitleIds")
                    && within(observation.path("start"), observation.path("end"), window),
                    "Gemini风险观察未绑定本次原视频、模型调用或授权窗口");
            visual |= Set.of("visual", "subtitle").contains(channel);
        }
        check(visual, "高风险不能仅以语音自证画面事实");
    }

    private static JsonNode riskRow(JsonNode rows, String key, String id) {
        JsonNode match = null;
        if (!rows.isArray()) return null;
        for (JsonNode row : rows) if (id.equals(row.path(key).asText())) {
            check(match == null, "高风险来源素材编号重复"); match = row;
        }
        return match;
    }

    private static boolean within(JsonNode start, JsonNode end, JsonNode window) {
        return start.isNumber() && end.isNumber() && window.path("start").isNumber() && window.path("end").isNumber()
                && Double.isFinite(start.asDouble()) && Double.isFinite(end.asDouble())
                && Double.isFinite(window.path("start").asDouble()) && Double.isFinite(window.path("end").asDouble())
                && 0 <= window.path("start").asDouble() && window.path("start").asDouble() <= start.asDouble()
                && start.asDouble() <= end.asDouble() && end.asDouble() <= window.path("end").asDouble();
    }

    private static long evidenceReceipt(JsonNode request, JsonNode receipt, List<Integer> expected, Set<String> sourceCalls) {
        check(receipt.path("nativeWorkflowProfile").equals(request.path("nativeWorkflowProfile"))
                && receipt.path("workflowPlanVersion").equals(request.path("workflowPlanVersion"))
                && receipt.path("sourceSupplementLimit").isIntegralNumber() && receipt.path("sourceSupplementLimit").asInt() == 1
                && receipt.path("modelGlobalConcurrency").isIntegralNumber() && receipt.path("modelGlobalConcurrency").asInt() == 4,
                "证据流计划、补证上限或并发不同");
        JsonNode counts = receipt.path("sourceSupplementCounts");
        check(counts.isObject() && counts.size() == expected.size(), "分集补证记录范围不同");
        for (int episode : expected) {
            JsonNode count = counts.path(Integer.toString(episode));
            check(count.isIntegralNumber() && count.asInt() >= 0 && count.asInt() <= 1, "分集源证据补读超限");
        }
        // The cast bootstrap is a real source call, and every bounded repair
        // attempt (including a protocol-correction attempt) owns one phase
        // slot. A final successful supplement is also represented by its
        // attempt record; it must never be silently collapsed into a count.
        JsonNode castCall = receipt.path("castIndexCall");
        JsonNode firstVideo = row(request.path("input").path("videos"), expected.getFirst());
        check(firstVideo != null && castCall.isObject(), "人物索引来源调用缺失");
        sourceCall(castCall, firstVideo, expected.getFirst(), request, sourceCalls);
        sourceSession(castCall, "onepass-cast-index-" + expected.getFirst());
        check(receipt.path("castIndex").path("sourceCall").isObject()
                && OutlineCodexHashes.json(receipt.path("castIndex").path("sourceCall"))
                .equals(OutlineCodexHashes.json(castCall)), "人物索引调用与摘要中的真实调用不同");
        check(receipt.path("castIndexFramesExtracted").isIntegralNumber()
                && receipt.path("castIndexFramesExtracted").asLong(-1) == castCall.path("localFramesExtracted").asLong(-2),
                "人物索引本地画面计数不同");
        JsonNode attemptRoot = receipt.path("sourceSupplementAttempts");
        check(attemptRoot.isObject() && attemptRoot.size() == expected.size(), "分集补证尝试记录范围不同");
        int attemptStages = 0;
        long attemptFrames = 0;
        for (int episode : expected) {
            JsonNode attempts = attemptRoot.path(Integer.toString(episode));
            check(attempts.isArray(), "分集补证尝试记录不是数组");
            check((counts.path(Integer.toString(episode)).asInt() == 0 && attempts.isEmpty())
                    || (counts.path(Integer.toString(episode)).asInt() == 1 && attempts.size() >= 1 && attempts.size() <= 2),
                    "分集补证次数与有界真实尝试数不同");
            int sequence = 0;
            for (JsonNode attempt : attempts) {
                String expectedSession = "evidence-flow-source-supplement-" + episode
                        + (sequence == 0 ? "" : "-protocol-correction");
                check(attempt.isObject() && attempt.path("attempt").isIntegralNumber()
                        && attempt.path("attempt").asInt(-1) == ++sequence
                        && expectedSession.equals(attempt.path("session").asText())
                        && (sequence == attempts.size() ? "completed" : "failed").equals(attempt.path("status").asText())
                        && request.path("nativeSourceModel").equals(attempt.path("model"))
                        && request.path("nativeSourceEffort").equals(attempt.path("effectiveEffort"))
                        && attempt.path("call").isObject(),
                        "补证尝试未绑定GPT/max实际调用");
                JsonNode actualCall = attempt.path("call");
                sourceCall(actualCall, firstVideoForEpisode(request, episode), episode, request, sourceCalls);
                sourceSession(actualCall, expectedSession);
                check((!attempt.has("callId") || attempt.path("callId").equals(actualCall.path("callId")))
                        && (!attempt.has("requestHash") || attempt.path("requestHash").equals(actualCall.path("requestHash")))
                        && attempt.path("resultSha256").equals(actualCall.path("resultSHA256"))
                        && attempt.path("modelCalls").equals(actualCall.path("stageHTTPAttempts")),
                        "补证尝试摘要与真实调用不一致");
                attemptFrames += actualCall.path("localFramesExtracted").asLong();
                attemptStages++;
            }
        }
        JsonNode metrics = receipt.path("phaseMetrics");
        int sourceStages = expected.size() + 1 + attemptStages, writerStages = expected.size() + 1;
        check(metrics.isArray() && metrics.size() == sourceStages + writerStages, "来源和生成阶段计时不完整");
        Set<String> sessions = new HashSet<>();
        int sourceCount = 0, writerCount = 0;
        Set<String> required = new LinkedHashSet<>();
        Set<String> writerSessions = new HashSet<>();
        required.add("onepass-cast-index-" + expected.getFirst());
        for (int episode : expected) {
            required.add("onepass-read-video-" + episode);
            for (JsonNode attempt : attemptRoot.path(Integer.toString(episode)))
                required.add(attempt.path("session").asText());
            required.add("onepass-write-outline-" + episode);
            writerSessions.add("onepass-write-outline-" + episode);
        }
        required.add("onepass-build-core");
        writerSessions.add("onepass-build-core");
        for (JsonNode metric : metrics) {
            String phase = metric.path("phase").asText();
            check(("source".equals(phase) || "writer".equals(phase))
                    && !metric.path("session").asText().isBlank() && sessions.add(metric.path("session").asText())
                    && duration(metric, "phaseQueueSeconds") && duration(metric, "ownedStageSeconds"), "阶段计时凭证无效");
            if ("source".equals(phase)) sourceCount++; else writerCount++;
            String session = metric.path("session").asText();
            check(required.contains(session)
                    && (writerSessions.contains(session) ? "writer" : "source").equals(phase),
                    "阶段计时缺少真实来源会话或角色绑定");
        }
        check(sourceCount == sourceStages && writerCount == writerStages, "阶段模型调用计数不同");
        for (String prefix : required)
            check(metrics.findValuesAsText("session").stream().filter(prefix::equals).count() == 1,
                    "阶段计时会话缺失或重复：" + prefix);
        return attemptFrames;
    }

    private static void sourceCall(JsonNode source, JsonNode video, int episode, JsonNode request, Set<String> seen) {
        boolean localMedia = OutlineCodexNativeVideoProfile.isLocalMediaFlow(request);
        check("completed".equals(source.path("status").asText())
                && (localMedia ? bool(source, "videoIncluded", false) && bool(source, "derivedMediaIncluded", true)
                    && "completed".equals(source.path("finishReason").asText())
                    : bool(source, "videoIncluded", true) && "STOP".equals(source.path("finishReason").asText()))
                && source.path("candidateCount").isIntegralNumber()
                && source.path("candidateCount").asInt() == 1 && source.path("episode").asInt(-1) == episode
                && source.path("videoSHA256").equals(video.path("sha256")) && source.path("videoBytes").isIntegralNumber()
                && source.path("videoBytes").asLong() > 0 && source.path("model").equals(request.path("nativeSourceModel"))
                && source.path("effort").equals(request.path("nativeSourceEffort"))
                && sha(source, "requestSHA256") && sha(source, "responseSHA256") && sha(source, "resultSHA256")
                && !source.path("callId").asText().isBlank() && seen.add(source.path("callId").asText()),
                "完整原视频主读或补读调用凭证无效");
        if (localMedia) {
            if (OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE.equals(request.path("nativeWorkflowProfile").asText()))
                check(!source.has("sourceVideoObservations") && !source.has("completeVideoSubmitted")
                        && !source.has("audioTrackIncluded") && !source.has("originalAudioPreserved")
                        && !source.has("windowSelection") && !source.has("providerWindowVerified"),
                        "GPT本地来源不能复用Gemini整片或音轨读取声明");
            check("gpt-local-media-responses".equals(source.path("transport").asText())
                    && "local-asr-and-png".equals(source.path("sourceReadMode").asText())
                    && source.path("mediaProfile").equals(request.path("nativeVideoMediaProfile"))
                    && source.path("localFramesExtracted").isIntegralNumber()
                    && source.path("localFramesExtracted").asLong() > 0
                    && source.path("inputImages").isIntegralNumber()
                    && source.path("inputImages").equals(source.path("localFramesExtracted")),
                    "GPT本地画面与字幕来源凭证不完整");
            JsonNode gateway = source.path("responseDiagnostics").path("gatewayConfiguration");
            check("outline-execution-config-v1".equals(gateway.path("schema").asText())
                    && gateway.path("model").equals(request.path("nativeSourceModel"))
                    && "max".equals(gateway.path("effectiveEffort").asText())
                    && "responses".equals(gateway.path("transport").asText())
                    && gateway.path("networkRoute").equals(request.path("nativeGatewayTransportRoute"))
                    && providerOriginAllowed(gateway.path("providerOrigin").asText())
                    && "/v1/responses".equals(gateway.path("endpoint").asText())
                    && "server-local-asr-png".equals(gateway.path("sourceMode").asText())
                    && bool(gateway, "gatewayConfigurationObserved", true)
                    && bool(gateway, "providerExecutionVerified", false),
                    "GPT原片来源网关角色凭证不完整");
        }
        if (OutlineCodexNativeVideoProfile.isGeminiIdFlow(request)) {
            check(bool(source, "derivedMediaIncluded", false) && bool(source, "audioTrackIncluded", true)
                    && "gemini-native-video".equals(source.path("transport").asText())
                    && "complete-original-mp4-with-audio".equals(source.path("sourceReadMode").asText())
                    && source.path("mediaProfile").equals(request.path("nativeVideoMediaProfile"))
                    && source.path("localFramesExtracted").isIntegralNumber() && source.path("localFramesExtracted").asLong(-1) == 0
                    && bool(source, "completeVideoSubmitted", true) && bool(source, "completeVideoRead", false)
                    && "prompt_only".equals(source.path("windowSelection").asText())
                    && bool(source, "providerWindowVerified", false), "Gemini来源没有完整原视频含音轨凭证");
            JsonNode gateway = source.path("responseDiagnostics").path("gatewayConfiguration");
            check("outline-execution-config-v1".equals(gateway.path("schema").asText())
                    && gateway.path("model").equals(request.path("nativeSourceModel"))
                    && gateway.path("requestedEffort").equals(request.path("nativeSourceEffort"))
                    && gateway.path("effectiveEffort").equals(request.path("nativeSourceEffort"))
                    && "gemini-generate-content".equals(gateway.path("transport").asText())
                    && gateway.path("networkRoute").equals(request.path("nativeGatewayTransportRoute"))
                    && providerOriginAllowed(gateway.path("providerOrigin").asText())
                    && "/v1beta/models/gemini-3.1-pro-low:generateContent".equals(gateway.path("endpoint").asText())
                    && "complete-original-mp4-with-audio".equals(gateway.path("sourceMode").asText())
                    && bool(gateway, "gatewayConfigurationObserved", true) && bool(gateway, "providerExecutionVerified", false),
                    "Gemini原视频来源网关角色凭证不完整");
        }
    }

    private static JsonNode firstVideoForEpisode(JsonNode request, int episode) {
        JsonNode video = row(request.path("input").path("videos"), episode);
        check(video != null, "补证调用缺少绑定原视频");
        return video;
    }

    private static void sourceSession(JsonNode call, String stage) {
        int attempts = call.path("stageHTTPAttempts").asInt(-1);
        check(call.path("stageHTTPAttempts").isIntegralNumber() && attempts >= 1 && attempts <= 3
                && (stage + "-http-" + (attempts - 1)).equals(call.path("session").asText())
                && call.path("executionId").isTextual() && !call.path("executionId").asText().isBlank(),
                "来源阶段会话与真实HTTP尝试不一致");
    }

    private static boolean hasSuccessfulSupplementCall(JsonNode attempts, JsonNode selected) {
        if (!attempts.isArray() || !selected.isObject()) return false;
        String id = selected.path("callId").asText();
        for (JsonNode attempt : attempts) {
            if ("completed".equals(attempt.path("status").asText())
                    && attempt.path("call").path("callId").asText().equals(id)
                    && OutlineCodexHashes.json(attempt.path("call")).equals(OutlineCodexHashes.json(selected))) return true;
        }
        return false;
    }

    private static boolean duration(JsonNode value, String field) {
        JsonNode number = value.path(field);
        return number.isNumber() && Double.isFinite(number.asDouble()) && number.asDouble() >= 0;
    }

    private static void writer(JsonNode call, JsonNode hash, JsonNode request, Set<String> seen) {
        check("gpt-6.1-sol".equals(call.path("model").asText()) && call.path("requestedEffort").equals(request.path("effort"))
                && "max".equals(call.path("effectiveEffort").asText()) && "chat-completions-direct".equals(call.path("transport").asText())
                && "stop".equals(call.path("finishReason").asText()) && bool(call, "completedResponseParsed", true)
                && bool(call, "modelReviewPerformed", false) && !call.path("executionId").asText().isBlank()
                && !call.path("session").asText().isBlank() && !call.path("callId").asText().isBlank()
                && seen.add(call.path("callId").asText()) && sha(call, "requestHash") && sha(call, "resultSha256")
                && call.path("resultSha256").equals(hash), "GPT完整生成调用绑定无效");
    }
    private static void programOnly(JsonNode value) {
        check(value.isObject() && bool(value, "programValidationPassed", true) && bool(value, "modelReviewPerformed", false)
                && bool(value, "programValidationOnly", true) && bool(value, "factualAccuracyVerified", false), "程序校验不能声明模型复核或事实通过");
    }
    private static JsonNode row(JsonNode array, int episode) {
        for (JsonNode value : array) if (value.path("episode").asInt(-1) == episode) return value;
        return null;
    }
    private static boolean bool(JsonNode value, String field, boolean expected) {
        return value.path(field).isBoolean() && value.path(field).asBoolean() == expected;
    }
    private static boolean sha(JsonNode value, String field) {
        return value.path(field).isTextual() && value.path(field).asText().matches("[a-f0-9]{64}");
    }
    private static void check(boolean condition, String message) {
        if (!condition) throw new BusinessException(422, "一次生成程序校验未通过：" + message);
    }
}
