package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.databind.MapperFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.FileAlreadyExistsException;
import java.nio.channels.FileChannel;
import java.nio.file.LinkOption;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.List;
import java.util.zip.GZIPInputStream;
import java.util.zip.GZIPOutputStream;
import org.springframework.stereotype.Component;

/** Immutable gzip proof files for r15 runtime-upgrade history. */
@Component
final class OutlineCodexProofArchive {
    private static final String VERSION = "r15-proof-archive-v1";
    private final OutlineWorkflowFiles files;
    private final ObjectMapper mapper;

    OutlineCodexProofArchive(OutlineWorkflowFiles files, ObjectMapper mapper) {
        this.files = files;
        this.mapper = mapper;
    }

    /** Read a complete historical entry only at a mutation/detail seam. Old
     * inline entries retain their exact r14 shape; pointer entries are verified
     * against their immutable originals before any field is trusted. */
    JsonNode resolveEntry(String jobId, JsonNode inline) {
        if (inline == null || !inline.isObject())
            throw new IllegalArgumentException("runtime history entry must be an object");
        JsonNode pointer = inline.get("proofArchive");
        if (pointer == null) return inline;
        if (!pointer.isObject()) throw new IllegalArgumentException("invalid archive pointer");
        JsonNode complete = read((ObjectNode) pointer, jobId, inline.path("priorRunId").asText(),
                inline.path("priorRevision").asInt(-1));
        validateProjection((ObjectNode) complete, (ObjectNode) inline);
        return complete;
    }

    /** Validation does not compact legacy entries or mutate payload/result. */
    void verifyPointers(String jobId, JsonNode payload) {
        JsonNode history = payload.path(OutlineCodexRuntimeUpgrade.HISTORY);
        if (history.isMissingNode()) return;
        if (!history.isArray()) throw new IllegalArgumentException("runtime history must be an array");
        for (JsonNode entry : history) resolveEntry(jobId, entry);
    }

    /** Complete archive first; compact inline terminal proof keeps normal
     * retry/upgrade validation independent from heavy history hydration. */
    ObjectNode compactPayload(String jobId, ObjectNode payload) {
        JsonNode history = payload.path(OutlineCodexRuntimeUpgrade.HISTORY);
        if (history.isMissingNode()) return payload;
        if (!history.isArray()) throw new IllegalArgumentException("runtime history must be an array");
        int index = 0;
        for (JsonNode row : history) {
            if (!row.isObject()) throw new IllegalArgumentException("runtime history entry must be an object");
            ObjectNode entry = (ObjectNode) row;
            String runId = entry.path("priorRunId").asText();
            int revision = entry.path("priorRevision").asInt(-1);
            JsonNode existingPointer = entry.get("proofArchive");
            if (existingPointer != null) {
                if (!existingPointer.isObject()) throw new IllegalArgumentException("invalid archive pointer");
                // Previously compacted records must never be archived as their
                // own originals. The full immutable record remains the audit.
                resolveEntry(jobId, entry);
            } else {
                ObjectNode pointer = write(jobId, index, runId, revision, entry);
                compactEntry(entry);
                entry.set("proofArchive", pointer);
                validateProjection((ObjectNode) read(pointer, jobId, runId, revision), entry);
            }
            index++;
        }
        return payload;
    }

    static void compactEntry(ObjectNode entry) {
        if (entry.path("priorExecution").isObject()) {
            ObjectNode execution = (ObjectNode) entry.get("priorExecution");
            if (execution.path("lastState").isObject())
                execution.set("lastState", terminalProjection((ObjectNode) execution.get("lastState")));
        }
        if (entry.path("quiescentProof").isObject())
            entry.set("quiescentProof", terminalProjection((ObjectNode) entry.get("quiescentProof")));
        if (entry.path("deploymentRecoveryProof").isObject()) {
            ObjectNode recovery = (ObjectNode) entry.get("deploymentRecoveryProof");
            if (recovery.path("sourceState").isObject())
                recovery.set("sourceState", terminalProjection((ObjectNode) recovery.get("sourceState")));
        }
        // Full old results/mappings remain verbatim inside immutable archive;
        // no old approval is reused by a new runner revision.
        entry.remove(List.of("priorResult", "priorMapping"));
    }

    private static ObjectNode terminalProjection(ObjectNode source) {
        ObjectNode result = source.objectNode();
        source.fields().forEachRemaining(field -> {
            if (!List.of("receipt", "result", "mapping", "preview").contains(field.getKey()))
                result.set(field.getKey(), field.getValue());
        });
        return result;
    }

    ObjectNode write(String jobId, int index, String priorRunId, int priorRevision, JsonNode completeEntry) {
        if (jobId == null || !jobId.matches("[a-f0-9]{32}") || priorRunId == null
                || !priorRunId.matches("[a-f0-9]{32}") || priorRevision < 0 || index < 0 || index > 9999)
            throw new IllegalArgumentException("invalid proof identity");
        validateCompleteEntry(completeEntry, jobId, priorRunId, priorRevision);
        byte[] raw = canonical(completeEntry);
        byte[] compressed = gzip(raw);
        String ref = jobId + "/codex-runtime-upgrades/" + String.format("%04d-%s-r%d.json.gz", index, priorRunId, priorRevision);
        Path target = files.path(ref);
        try {
            rejectSymlinks(target, files.jobDirectory(jobId));
            Files.createDirectories(target.getParent());
            if (Files.notExists(target, LinkOption.NOFOLLOW_LINKS)) {
                Path temporary = Files.createTempFile(target.getParent(), "proof-", ".tmp");
                try {
                    Files.write(temporary, compressed);
                    try (FileChannel channel = FileChannel.open(temporary, StandardOpenOption.WRITE)) { channel.force(true); }
                    // The link is an atomic no-replace publication of fully
                    // fsynced bytes. A concurrent writer cannot replace proof.
                    try { Files.createLink(target, temporary); }
                    catch (FileAlreadyExistsException race) { /* verified below */ }
                } finally { Files.deleteIfExists(temporary); }
            }
            rejectSymlinks(target, files.jobDirectory(jobId));
            verifyBytes(target, raw, compressed);
        } catch (IOException failure) {
            throw new IllegalStateException("immutable proof archive unavailable", failure);
        }
        return pointer(ref, jobId, priorRunId, priorRevision, raw, compressed);
    }

    JsonNode read(ObjectNode pointer, String jobId, String priorRunId, int priorRevision) {
        if (pointer == null || jobId == null || !jobId.matches("[a-f0-9]{32}")
                || priorRunId == null || !priorRunId.matches("[a-f0-9]{32}") || priorRevision < 0
                || !VERSION.equals(pointer.path("version").asText()) || !jobId.equals(pointer.path("jobId").asText())
                || !priorRunId.equals(pointer.path("priorRunId").asText())
                || priorRevision != pointer.path("priorRevision").asInt(-1)
                || !"gzip".equals(pointer.path("compression").asText())
                || !pointer.path("path").asText().matches(jobId + "/codex-runtime-upgrades/[0-9]{4}-"
                        + priorRunId + "-r" + priorRevision + "\\.json\\.gz"))
            throw new IllegalArgumentException("proof pointer identity mismatch");
        try {
            rejectSymlinks(files.path(pointer.path("path").asText()), files.jobDirectory(jobId));
            byte[] compressed = files.read(pointer.path("path").asText());
            if (!pointer.path("compressedSha256").asText().equals(sha256(compressed))
                    || pointer.path("compressedBytes").asLong(-1) != compressed.length)
                throw new IllegalArgumentException("proof archive compressed hash or size mismatch");
            byte[] raw = gunzip(compressed);
            if (!pointer.path("sha256").asText().equals(sha256(raw))
                    || !pointer.path("compressedSha256").asText().equals(sha256(compressed))
                    || pointer.path("bytes").asLong(-1) != raw.length
                    || pointer.path("compressedBytes").asLong(-1) != compressed.length)
                throw new IllegalArgumentException("proof archive hash or size mismatch");
            JsonNode complete = mapper.readTree(raw);
            validateCompleteEntry(complete, jobId, priorRunId, priorRevision);
            return complete;
        } catch (IOException failure) {
            throw new IllegalStateException("proof archive cannot be read", failure);
        }
    }

    private static void validateCompleteEntry(JsonNode entry, String jobId, String runId, int revision) {
        if (entry == null || !entry.isObject() || !runId.equals(entry.path("priorRunId").asText())
                || revision != entry.path("priorRevision").asInt(-1))
            throw new IllegalArgumentException("proof entry identity mismatch");
        JsonNode execution = entry.path("priorExecution");
        JsonNode request = execution.path("request");
        JsonNode proof = entry.path("quiescentProof");
        boolean recovery = "same-job-zero-call-runtime-recovery-v1".equals(
                entry.path("deploymentRecoveryProof").path("profile").asText());
        if (recovery) validateRecovery(entry, jobId, runId, revision);
        if (!execution.isObject() || !request.isObject() || !request.path("input").isObject() || !proof.isObject()
                || (!recovery && (!runId.equals(execution.path("runId").asText())
                    || !runId.equals(proof.path("runId").asText())))
                || !jobId.equals(request.path("jobId").asText())
                || revision != request.path("revision").asInt(-1)
                || !request.path("inputFingerprint").asText().matches("[a-f0-9]{64}")
                || !OutlineCodexHashes.json(request.path("input")).equals(request.path("inputFingerprint").asText())
                || !request.path("inputFingerprint").asText().equals(entry.path("priorInputFingerprint").asText())
                || !request.path("expectedRuntimeFingerprint").asText().matches("[a-f0-9]{64}")
                || !request.path("expectedRuntimeFingerprint").asText().equals(entry.path("fromRuntimeFingerprint").asText())
                || (!recovery && !request.path("inputFingerprint").asText().equals(proof.path("inputFingerprint").asText())))
            throw new IllegalArgumentException("proof entry request/terminal binding mismatch");
    }

    private static void validateRecovery(JsonNode entry, String jobId, String runId, int revision) {
        JsonNode recovery = entry.path("deploymentRecoveryProof");
        JsonNode source = recovery.path("sourceState");
        JsonNode request = entry.path("priorExecution").path("request");
        if (!source.isObject() || !jobId.equals(source.path("jobId").asText())
                || !source.path("runId").equals(recovery.path("sourceRunId"))
                || !source.path("revision").equals(recovery.path("sourceRevision"))
                || !source.path("inputFingerprint").equals(recovery.path("sourceInputFingerprint"))
                || !OutlineCodexRecoveryArchiveBindings.sourceMatches(entry, request, recovery, source)
                || !entry.path("toRuntimeFingerprint").equals(recovery.path("targetRuntimeFingerprint"))
                || !source.path("quiescent").isBoolean() || !source.path("quiescent").asBoolean()
                || source.path("ownedProcessCount").asInt(-1) != 0)
            throw new IllegalArgumentException("deployment recovery source mismatch");
        boolean found = false;
        for (JsonNode rejected : recovery.path("rejectedRuns")) {
            if (runId.equals(rejected.path("runId").asText()) && revision == rejected.path("revision").asInt(-1)
                    && request.path("inputFingerprint").equals(rejected.path("inputFingerprint"))
                    && jobId.equals(rejected.path("jobId").asText())
                    && rejected.path("quiescent").isBoolean() && rejected.path("quiescent").asBoolean()
                    && rejected.path("ownedProcessCount").asInt(-1) == 0 && rejected.path("modelCalls").asInt(-1) == 0)
                found = true;
        }
        if (!found) throw new IllegalArgumentException("deployment recovery rejected-run mismatch");
    }

    private static void validateProjection(ObjectNode complete, ObjectNode inline) {
        ObjectNode expected = inline.deepCopy();
        expected.remove("proofArchive");
        ObjectNode actual = complete.deepCopy();
        compactEntry(actual);
        actual.remove("proofArchive");
        if (!actual.equals(expected)) throw new IllegalArgumentException("inline proof projection mismatch");
    }

    private ObjectNode pointer(String ref, String jobId, String runId, int revision, byte[] raw, byte[] compressed) {
        ObjectNode pointer = mapper.createObjectNode().put("version", VERSION).put("path", ref)
                .put("jobId", jobId).put("priorRunId", runId).put("priorRevision", revision)
                .put("compression", "gzip").put("sha256", sha256(raw)).put("bytes", raw.length)
                .put("compressedSha256", sha256(compressed)).put("compressedBytes", compressed.length);
        return pointer;
    }

    private byte[] canonical(JsonNode value) {
        try {
            ObjectMapper ordered = mapper.copy()
                    .configure(MapperFeature.SORT_PROPERTIES_ALPHABETICALLY, true)
                    .configure(SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS, true)
                    .setSerializationInclusion(JsonInclude.Include.ALWAYS);
            return ordered.writeValueAsBytes(value);
        } catch (IOException failure) { throw new IllegalStateException("proof serialization failed", failure); }
    }

    private static byte[] gzip(byte[] raw) {
        try {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            try (GZIPOutputStream gzip = new GZIPOutputStream(output)) { gzip.write(raw); }
            return output.toByteArray();
        } catch (IOException failure) { throw new IllegalStateException("proof compression failed", failure); }
    }

    private static byte[] gunzip(byte[] compressed) throws IOException {
        try (GZIPInputStream gzip = new GZIPInputStream(new ByteArrayInputStream(compressed));
                ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            gzip.transferTo(output); return output.toByteArray();
        }
    }

    private static void verifyBytes(Path target, byte[] raw, byte[] compressed) throws IOException {
        byte[] saved = Files.readAllBytes(target);
        if (!MessageDigest.isEqual(saved, compressed) || !MessageDigest.isEqual(gunzip(saved), raw))
            throw new IOException("immutable proof archive collision");
    }

    private static void rejectSymlinks(Path target, Path jobDirectory) throws IOException {
        for (Path cursor = target; cursor != null && cursor.startsWith(jobDirectory); cursor = cursor.getParent())
            if (Files.isSymbolicLink(cursor)) throw new IOException("proof archive path contains symbolic link");
        if (!target.startsWith(jobDirectory)) throw new IOException("proof archive outside job directory");
    }

    private static String sha256(byte[] bytes) {
        try { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes)); }
        catch (Exception failure) { throw new IllegalStateException(failure); }
    }
}
