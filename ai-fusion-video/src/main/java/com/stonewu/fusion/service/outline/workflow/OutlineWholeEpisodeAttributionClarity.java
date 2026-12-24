package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 只检查稿件能否独立说明指代；不替原片审查推断发话者或行动对象。 */
final class OutlineWholeEpisodeAttributionClarity {
    static final String VERSION = "whole-attribution-clarity-v1";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final Pattern SOURCELESS_REPLY = Pattern.compile("(?:随后|接下来|接着|之后|后来|紧接着)的(?:话语|话|说法|回应|回答)");
    private static final String BOUNDARY = "。！？；\n“”‘’「」『』\"'";

    private OutlineWholeEpisodeAttributionClarity() { }

    static ArrayNode risks(JsonNode draft) {
        Set<String> participants = new LinkedHashSet<>(List.of("他们", "她们", "他", "她", "对方", "男子", "女子", "男孩", "女孩", "哥哥", "姐姐", "弟弟", "妹妹", "父亲", "母亲", "孩子"));
        for (JsonNode character : draft.path("characters")) {
            String name = character.path("name").asText().strip();
            if (!name.isEmpty()) participants.add(name);
        }
        String roles = participants.stream().sorted(Comparator.comparingInt(String::length).reversed())
                .map(Pattern::quote).reduce((left, right) -> left + "|" + right).orElseThrow();
        Pattern indirectQuestion = Pattern.compile("(?:反问|追问|质问|询问|问|嗔怪|责怪|打趣)(?:了)?(?:" + roles
                + ")(?<reported>[^，," + BOUNDARY + "]{1,100}?)(?:自己|自身)");
        Pattern explicitReflexive = Pattern.compile("(?:" + roles + ")(?:自己|自身)$");
        Pattern explicitSource = Pattern.compile("(?:" + roles + ")(?:的)?$");
        Pattern namedSourceAfter = Pattern.compile("^(?:是(?:" + roles + ")|[^，,不未非" + BOUNDARY
                + "]{0,8}?(?:由|来自|出自)(?:这位|那位|这名|那名)?(?:" + roles + "))");
        ArrayNode result = JSON.arrayNode();
        for (String table : List.of("episodes", "events", "characters")) for (int row = 0; row < draft.path(table).size(); row++) {
            var fields = draft.path(table).path(row).fields();
            while (fields.hasNext()) {
                var field = fields.next();
                if (!field.getValue().isTextual()) continue;
                String text = field.getValue().asText(), path = table + "[" + row + "]." + field.getKey();
                Matcher question = indirectQuestion.matcher(text);
                while (question.find()) {
                    if (quotedAt(text, question.start())
                            || explicitReflexive.matcher(question.group("reported")
                            + text.substring(question.end() - 2, question.end())).find()) continue;
                    add(result, path, question.group(), "间接问答同时涉及发话者和被问者，却用未明确归属的反身词承接行动。",
                            "按原片明确每个动作的施事、受事和发话人，用已核姓名或稳定称谓替代有歧义的反身词；不能仅在审查依据中解释指代，也不能借别栏或原片让读者猜对象。");
                }
                Matcher reply = SOURCELESS_REPLY.matcher(text);
                while (reply.find()) {
                    if (quotedAt(text, reply.start()) || explicitSource.matcher(text.substring(0, reply.start())).find()
                            || namedSourceAfter.matcher(text.substring(reply.end())).find()) continue;
                    int end = reply.end();
                    while (end < text.length() && BOUNDARY.indexOf(text.charAt(end)) < 0) end++;
                    add(result, path, text.substring(reply.start(), end), "承接的言语仅以先后顺序命名，没有明确本轮发话来源。",
                            "回看原片确认承接话语的发话者；不同人物接话时重新点明姓名或称谓主语，同一人续说也须明确来源。不能用抽象的话语承接掩盖发话者切换，不能将听者的回应沿用前一人的主语。");
                }
            }
        }
        return result;
    }

    static void check(ObjectNode review, JsonNode draft) {
        for (JsonNode risk : risks(draft)) {
            String field = risk.path("field").asText(), quote = risk.path("draftQuote").asText();
            int index = -1;
            for (int i = 0; i < review.path("issues").size(); i++) {
                JsonNode issue = review.path("issues").path(i);
                if (issue.path("field").asText().equals(field) && issue.path("code").asText().equals("readability")
                        && issue.path("draftQuote").asText().equals(quote)) { index = i; break; }
            }
            if (index < 0) {
                index = review.path("issues").size();
                ObjectNode issue = risk.deepCopy();
                issue.put("code", "readability").put("sourceStartSeconds", 0).put("sourceEndSeconds", 0);
                review.withArray("issues").add(issue);
            }
            review.put("passed", false);
            if (field.startsWith("episodes[0].")) for (JsonNode check : review.path("narrativeChecks")) {
                if (field.equals("episodes[0]." + check.path("field").asText()) && check.path("status").asText().equals("supported"))
                    ((ObjectNode) check).put("status", "needs_revision").put("issueIndex", index);
            }
            for (JsonNode check : review.path("dialogueAttributionChecks")) {
                String checkedQuote = check.path("draftQuote").asText();
                if (field.equals(check.path("field").asText()) && (checkedQuote.contains(quote) || quote.contains(checkedQuote)))
                    ((ObjectNode) check).put("status", "uncertain");
            }
        }
    }

    private static void add(ArrayNode risks, String field, String quote, String reason, String instruction) {
        risks.addObject().put("field", field).put("draftQuote", quote)
                .put("evidence", "程序文字指代检查：" + reason + "这里只定位稿件歧义，不判断原片事实；正确归属须独立核对原片。")
                .put("instruction", instruction);
    }

    private static boolean quotedAt(String text, int index) {
        List<Character> ends = new ArrayList<>();
        for (int i = 0; i < index; i++) {
            char value = text.charAt(i);
            if (!ends.isEmpty() && value == ends.getLast()) { ends.removeLast(); continue; }
            switch (value) {
                case '“' -> ends.add('”');
                case '‘' -> ends.add('’');
                case '「' -> ends.add('」');
                case '『' -> ends.add('』');
                case '"' -> ends.add('"');
                case '\'' -> ends.add('\'');
                default -> { }
            }
        }
        return !ends.isEmpty();
    }
}
