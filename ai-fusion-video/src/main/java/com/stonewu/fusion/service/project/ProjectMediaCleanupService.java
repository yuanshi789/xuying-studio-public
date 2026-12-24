package com.stonewu.fusion.service.project;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.entity.storage.StorageConfig;
import com.stonewu.fusion.service.storage.ResolvedS3StorageConfig;
import com.stonewu.fusion.service.storage.S3ClientFactory;
import com.stonewu.fusion.service.storage.S3StorageConfigResolver;
import com.stonewu.fusion.service.storage.StorageConfigService;
import com.stonewu.fusion.service.storage.StorageTypes;
import com.stonewu.fusion.service.storage.StorageUrlResolver;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import software.amazon.awssdk.services.s3.S3Client;
import software.amazon.awssdk.services.s3.model.DeleteObjectRequest;
import software.amazon.awssdk.services.s3.model.ListObjectsV2Request;
import software.amazon.awssdk.services.s3.model.ListObjectsV2Response;

import java.io.IOException;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.DirectoryNotEmptyException;
import java.nio.file.InvalidPathException;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.stream.Stream;

/**
 * Collects project-owned persisted media and removes it only after a live-reference scan.
 *
 * <p>The service deliberately accepts only our local {@code /media/} URLs or URLs that can
 * be mapped back to an enabled S3 configuration. Arbitrary HTTP URLs are never deleted.</p>
 *
 * <p>{@link #deleteIfUnreferenced(Descriptor)} is intended to run after the project's database
 * rows have been removed (or marked deleted). Calling it before that point is safe: the rows
 * still reference their media and the method skips deletion.</p>
 */
@Service
public class ProjectMediaCleanupService {

    private static final String DEFAULT_LOCAL_MEDIA_BASE_PATH = "./data/media";
    private static final String LOCAL_MEDIA_PREFIX = "/media/";

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final StorageConfigService storageConfigs;
    private final S3StorageConfigResolver s3Configs;
    private final S3ClientFactory s3Clients;

    public ProjectMediaCleanupService(JdbcTemplate jdbc, ObjectMapper mapper,
            StorageConfigService storageConfigs, S3StorageConfigResolver s3Configs,
            S3ClientFactory s3Clients) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.storageConfigs = storageConfigs;
        this.s3Configs = s3Configs;
        this.s3Clients = s3Clients;
    }

    /** A JSON-safe object identity; it intentionally contains no credentials. */
    public record Descriptor(Long configId, String localBasePath, String key, String url,
            StorageIdentity storageIdentity) {
        /** Local files have no remote storage identity. */
        public Descriptor(Long configId, String localBasePath, String key, String url) {
            this(configId, localBasePath, key, url, null);
            if (localBasePath == null) throw new IllegalArgumentException("S3 media requires a storage identity");
        }

        public Descriptor {
            if (key == null || key.isBlank()) {
                throw new IllegalArgumentException("media key must not be blank");
            }
            if (url == null || url.isBlank()) {
                throw new IllegalArgumentException("media URL must not be blank");
            }
        }
    }

    /** Credentials may rotate; the endpoint, bucket and complete public-domain path must not. */
    public record StorageIdentity(String endpoint, String bucketName, String customDomain) {
        static StorageIdentity from(ResolvedS3StorageConfig config) {
            return new StorageIdentity(config.endpoint(), config.bucketName(), config.customDomain());
        }
    }

    /**
     * Collect media values currently stored by the specified project. Values which are not
     * safely owned by the configured local/S3 backend are intentionally omitted.
     */
    public List<Descriptor> collect(Long projectId) {
        if (projectId == null || projectId <= 0) {
            throw new IllegalArgumentException("projectId must be positive");
        }

        LinkedHashMap<String, Descriptor> descriptors = new LinkedHashMap<>();
        for (ProjectMediaQuery query : PROJECT_MEDIA_QUERIES) {
            List<Map<String, Object>> rows = query.projectScoped()
                    ? jdbc.queryForList(query.sql(), projectId)
                    : jdbc.queryForList(query.sql());
            for (Map<String, Object> row : rows) {
                for (Object value : row.values()) {
                    collectValue(value, descriptors);
                }
            }
        }
        collectLocalProjectMedia(projectId, descriptors);
        collectS3ProjectMedia(projectId, descriptors);
        return List.copyOf(descriptors.values());
    }

    /**
     * Resolve media references from a single JSON document without querying
     * project rows. Task cleanup uses this before compacting a completed
     * outline payload, so the durable cleanup plan retains the exact objects
     * that belonged to the task while the database keeps only display data.
     */
    public List<Descriptor> collectDescriptors(JsonNode... values) {
        LinkedHashMap<String, Descriptor> descriptors = new LinkedHashMap<>();
        if (values != null) {
            for (JsonNode value : values) collectJson(value, descriptors);
        }
        return List.copyOf(descriptors.values());
    }

    /**
     * Enumerates local outline media whose URL was superseded or only existed in a
     * checkpoint. Database rows cannot discover those files after a completed task
     * compacts its payload, so the project prefix is scanned as a cleanup fallback.
     */
    private void collectLocalProjectMedia(Long projectId, Map<String, Descriptor> output) {
        LinkedHashMap<String, Path> bases = new LinkedHashMap<>();
        addLocalBase(bases, Path.of(DEFAULT_LOCAL_MEDIA_BASE_PATH));
        StorageConfig defaultConfig = storageConfigs.getDefaultConfig();
        if (defaultConfig != null && !StorageTypes.isS3Like(defaultConfig.getType())
                && defaultConfig.getBasePath() != null && !defaultConfig.getBasePath().isBlank()) {
            addLocalBase(bases, Path.of(defaultConfig.getBasePath()));
        }
        for (StorageConfig config : storageConfigs.getEnabledList()) {
            if (StorageTypes.isS3Like(config.getType())
                    || config.getBasePath() == null || config.getBasePath().isBlank()) continue;
            addLocalBase(bases, Path.of(config.getBasePath()));
        }
        for (Map.Entry<String, Path> entry : bases.entrySet()) {
            Path base = entry.getValue();
            Path outline = base.resolve("outline").normalize();
            if (!outline.startsWith(base) || !Files.isDirectory(outline, LinkOption.NOFOLLOW_LINKS)) continue;
            try (Stream<Path> users = Files.list(outline)) {
                for (Path user : users.toList()) {
                    if (Files.isSymbolicLink(user) || !Files.isDirectory(user, LinkOption.NOFOLLOW_LINKS)
                            || !user.getFileName().toString().matches("[0-9]+")) continue;
                    Path project = user.resolve(Long.toString(projectId)).normalize();
                    if (!project.startsWith(outline) || Files.isSymbolicLink(project)
                            || !Files.isDirectory(project, LinkOption.NOFOLLOW_LINKS)) continue;
                    collectLocalFiles(base, project, output);
                }
            } catch (IOException failure) {
                throw new IllegalStateException("Project media local scan failed: " + outline, failure);
            }
        }
    }

    private void addLocalBase(Map<String, Path> bases, Path candidate) {
        Path normalized = candidate.toAbsolutePath().normalize();
        bases.putIfAbsent(normalized.toString(), normalized);
    }

    private void collectLocalFiles(Path base, Path project, Map<String, Descriptor> output) throws IOException {
        try (Stream<Path> entries = Files.walk(project)) {
            for (Path entry : entries.toList()) {
                if (Files.isSymbolicLink(entry) || !Files.isRegularFile(entry, LinkOption.NOFOLLOW_LINKS)) continue;
                Path normalized = entry.toAbsolutePath().normalize();
                if (!normalized.startsWith(base) || !noSymlinkPath(base, normalized)) continue;
                String key = base.relativize(normalized).toString().replace("\\", "/");
                if (!safeKey(key)) continue;
                Descriptor descriptor = new Descriptor(null, base.toString(), key,
                        LOCAL_MEDIA_PREFIX + key);
                output.putIfAbsent(descriptorKey(descriptor), descriptor);
            }
        }
    }

    /** Includes intermediate exports/evidence whose URL was superseded in the database. */
    private void collectS3ProjectMedia(Long projectId, Map<String, Descriptor> output) {
        StorageUrlResolver urls = new StorageUrlResolver();
        for (StorageConfig config : storageConfigs.getEnabledList()) {
            if (!StorageTypes.isS3Like(config.getType())) continue;
            ResolvedS3StorageConfig resolved = s3Configs.resolve(config);
            S3Client client = s3Clients.getClient(resolved);
            String configuredPrefix = resolved.basePath() == null ? ""
                    : resolved.basePath().replace("\\", "/").replaceAll("^/+|/+$", "");
            if (!configuredPrefix.isEmpty() && !safeKey(configuredPrefix)) {
                throw new IllegalStateException("Unsafe S3 media prefix for config " + config.getId());
            }
            String outlinePrefix = (configuredPrefix.isEmpty() ? "" : configuredPrefix + "/") + "outline/";
            Set<String> users = new LinkedHashSet<>();
            String token = null;
            do {
                ListObjectsV2Response response = client.listObjectsV2(ListObjectsV2Request.builder()
                        .bucket(resolved.bucketName()).prefix(outlinePrefix).delimiter("/")
                        .continuationToken(token).build());
                for (var common : response.commonPrefixes()) {
                    String prefix = common.prefix();
                    if (prefix != null && prefix.startsWith(outlinePrefix)) {
                        String user = prefix.substring(outlinePrefix.length());
                        if (user.matches("[0-9]+/")) users.add(user);
                    }
                }
                token = nextToken(response);
            } while (token != null);
            for (String user : users) {
                String projectPrefix = outlinePrefix + user + projectId + "/";
                token = null;
                do {
                    ListObjectsV2Response response = client.listObjectsV2(ListObjectsV2Request.builder()
                            .bucket(resolved.bucketName()).prefix(projectPrefix).continuationToken(token).build());
                    for (var object : response.contents()) {
                        String key = object.key();
                        if (key != null && key.startsWith(projectPrefix) && safeKey(key)) {
                            Descriptor descriptor = new Descriptor(config.getId(), null, key,
                                    urls.resolvePublicUrl(resolved, key), StorageIdentity.from(resolved));
                            output.putIfAbsent(descriptorKey(descriptor), descriptor);
                        }
                    }
                    token = nextToken(response);
                } while (token != null);
            }
        }
    }

    private String nextToken(ListObjectsV2Response response) {
        if (!Boolean.TRUE.equals(response.isTruncated())) return null;
        String token = response.nextContinuationToken();
        if (token == null || token.isBlank()) throw new IllegalStateException("Truncated S3 listing has no continuation token");
        return token;
    }

    /** Deletes project-specific local files individually, retaining anything still shared. */
    public void deleteLocalDirectoryIfUnreferenced(Path root, Path directory) {
        Path base = root.toAbsolutePath().normalize();
        Path target = directory.toAbsolutePath().normalize();
        if (!target.startsWith(base) || target.equals(base) || !noSymlinkPath(base, target)) {
            throw new IllegalArgumentException("Unsafe project media directory");
        }
        if (Files.notExists(target, LinkOption.NOFOLLOW_LINKS)) return;
        try (Stream<Path> entries = Files.walk(target)) {
            for (Path entry : entries.sorted(Comparator.reverseOrder()).toList()) {
                BasicFileAttributes attributes = Files.readAttributes(entry, BasicFileAttributes.class,
                        LinkOption.NOFOLLOW_LINKS);
                if (attributes.isRegularFile()) {
                    String key = base.relativize(entry).toString().replace("\\", "/");
                    deleteIfUnreferenced(new Descriptor(null, base.toString(), key, LOCAL_MEDIA_PREFIX + key));
                } else if (attributes.isDirectory()) {
                    try {
                        Files.deleteIfExists(entry);
                    } catch (DirectoryNotEmptyException sharedContent) {
                        // A file still referenced elsewhere (or a symlink) must keep its directory.
                    }
                }
            }
        } catch (IOException failure) {
            throw new IllegalStateException("Project media directory cleanup failed: " + target, failure);
        }
    }

    /**
     * Deletes one exact local file or S3 object when no surviving row references it.
     * Returns {@code true} only after a physical delete succeeds (or the object was already
     * absent). Invalid/unowned descriptors and still-referenced media return {@code false}.
     * Database, filesystem and object-store failures propagate so the durable cleanup queue can retry.
     */
    public boolean deleteIfUnreferenced(Descriptor descriptor) {
        if (descriptor == null || isReferenced(descriptor)) {
            return false;
        }
        if (descriptor.localBasePath() != null) {
            return deleteLocal(descriptor);
        }
        return deleteS3(descriptor);
    }

    private void collectValue(Object value, Map<String, Descriptor> output) {
        if (value == null) return;
        if (value instanceof byte[] bytes) {
            collectText(new String(bytes, StandardCharsets.UTF_8), output);
            return;
        }
        collectText(String.valueOf(value), output);
    }

    private void collectText(String text, Map<String, Descriptor> output) {
        if (text == null || text.isBlank()) return;
        String trimmed = text.trim();
        if (looksLikeUrl(trimmed)) {
            descriptorForUrl(trimmed).ifPresent(descriptor ->
                    output.putIfAbsent(descriptorKey(descriptor), descriptor));
            return;
        }
        if (!(trimmed.startsWith("{") || trimmed.startsWith("["))) return;
        try {
            collectJson(mapper.readTree(trimmed), output);
        } catch (IOException ignored) {
            // A JSON column can contain a legacy non-JSON payload. It is not safe to infer an
            // object key from arbitrary text, so leave it for the reference scan only.
        }
    }

    private void collectJson(JsonNode node, Map<String, Descriptor> output) {
        if (node == null || node.isNull()) return;
        if (node.isTextual()) {
            String value = node.asText().trim();
            if (looksLikeUrl(value)) {
                descriptorForUrl(value).ifPresent(descriptor ->
                        output.putIfAbsent(descriptorKey(descriptor), descriptor));
            }
            return;
        }
        node.elements().forEachRemaining(child -> collectJson(child, output));
    }

    private boolean looksLikeUrl(String value) {
        return value.startsWith(LOCAL_MEDIA_PREFIX)
                || value.startsWith("http://") || value.startsWith("https://");
    }

    /** Resolves a persisted media URL into an owned deletion descriptor. */
    public Optional<Descriptor> descriptorForUrl(String url) {
        if (url.startsWith(LOCAL_MEDIA_PREFIX)) {
            return localDescriptor(url);
        }
        List<Descriptor> matches = new ArrayList<>();
        for (StorageConfig config : storageConfigs.getEnabledList()) {
            if (!StorageTypes.isS3Like(config.getType())) continue;
            try {
                ResolvedS3StorageConfig resolved = s3Configs.resolve(config);
                String key = extractS3Key(url, resolved);
                if (key != null && safeKey(key)) {
                    matches.add(new Descriptor(config.getId(), null, key, url, StorageIdentity.from(resolved)));
                }
            } catch (RuntimeException ignored) {
                // A stale/invalid config must never turn an external URL into a delete target.
            }
        }
        // When multiple enabled configurations can own the same public URL, refusing
        // to guess prevents deletion from the wrong bucket after a config rotation.
        return matches.size() == 1 ? Optional.of(matches.getFirst()) : Optional.empty();
    }

    private Optional<Descriptor> localDescriptor(String url) {
        String key = url.substring(LOCAL_MEDIA_PREFIX.length());
        if (!safeKey(key)) return Optional.empty();
        StorageConfig config = storageConfigs.getDefaultConfig();
        String base = config == null || StorageTypes.isS3Like(config.getType())
                || config.getBasePath() == null || config.getBasePath().isBlank()
                ? DEFAULT_LOCAL_MEDIA_BASE_PATH : config.getBasePath();
        Path normalized = Path.of(base).toAbsolutePath().normalize();
        return Optional.of(new Descriptor(config == null || StorageTypes.isS3Like(config.getType()) ? null : config.getId(),
                normalized.toString(), key, url));
    }

    public boolean isReferenced(Descriptor descriptor) {
        if (descriptor == null) return false;
        Set<String> needles = new LinkedHashSet<>();
        needles.add(descriptor.url());
        needles.add(descriptor.key());
        for (String needle : needles) {
            if (needle.isBlank()) continue;
            String pattern = "%" + escapeLike(needle) + "%";
            for (ReferenceQuery query : REFERENCE_QUERIES) {
                Integer found = jdbc.queryForObject(query.sql(), Integer.class,
                        repeatedPattern(query.sql(), pattern));
                if (found != null && found.intValue() > 0) return true;
            }
        }
        return false;
    }

    private String descriptorKey(Descriptor descriptor) {
        String storage = descriptor.localBasePath() == null
                ? "s3:" + descriptor.configId()
                : "local:" + descriptor.localBasePath();
        return storage + "\n" + descriptor.key();
    }

    private boolean deleteLocal(Descriptor descriptor) {
        try {
            if (!descriptor.url().equals(LOCAL_MEDIA_PREFIX + descriptor.key())) return false;
            Path base = Path.of(descriptor.localBasePath()).toAbsolutePath().normalize();
            Path target = base.resolve(descriptor.key()).normalize();
            if (!target.startsWith(base) || target.equals(base) || !safeKey(descriptor.key())
                    || !noSymlinkPath(base, target)) return false;
            if (Files.notExists(target, LinkOption.NOFOLLOW_LINKS)) return true;
            BasicFileAttributes attributes = Files.readAttributes(target, BasicFileAttributes.class,
                    LinkOption.NOFOLLOW_LINKS);
            if (!attributes.isRegularFile()) return false;
            Files.deleteIfExists(target);
            return true;
        } catch (InvalidPathException failure) {
            return false;
        } catch (IOException failure) {
            throw new IllegalStateException("Project media local deletion failed: " + descriptor.url(), failure);
        }
    }

    private boolean deleteS3(Descriptor descriptor) {
        if (descriptor.configId() == null || descriptor.localBasePath() != null) return false;
        StorageConfig config = storageConfigs.getById(descriptor.configId());
        if (!StorageTypes.isS3Like(config.getType())) {
            throw new IllegalStateException("S3 media storage type changed; retaining cleanup for config " + descriptor.configId());
        }
        ResolvedS3StorageConfig resolved = s3Configs.resolve(config);
        if (descriptor.storageIdentity() == null || !descriptor.storageIdentity().equals(StorageIdentity.from(resolved))) {
            throw new IllegalStateException("S3 media storage identity changed or missing; retaining cleanup for config " + descriptor.configId());
        }
        String exactKey = extractS3Key(descriptor.url(), resolved);
        if (!Objects.equals(exactKey, descriptor.key()) || !safeKey(exactKey)) return false;
        S3Client client = s3Clients.getClient(resolved);
        client.deleteObject(DeleteObjectRequest.builder().bucket(resolved.bucketName())
                .key(exactKey).build());
        return true;
    }

    private boolean noSymlinkPath(Path base, Path target) {
        if (Files.isSymbolicLink(base)) return false;
        Path cursor = base;
        for (Path part : base.relativize(target)) {
            cursor = cursor.resolve(part);
            if (Files.isSymbolicLink(cursor)) return false;
        }
        return true;
    }

    private Object[] repeatedPattern(String sql, String pattern) {
        int count = (int) sql.chars().filter(ch -> ch == '?').count();
        Object[] arguments = new Object[count];
        Arrays.fill(arguments, pattern);
        return arguments;
    }

    private boolean safeKey(String key) {
        if (key == null || key.isBlank() || key.startsWith("/") || key.contains("\\")) return false;
        for (String part : key.split("/", -1)) {
            if (part.isBlank() || ".".equals(part) || "..".equals(part)
                    || part.contains("%2e") || part.contains("%2E")) return false;
        }
        return true;
    }

    private String extractS3Key(String url, ResolvedS3StorageConfig config) {
        URI actual;
        try {
            actual = URI.create(url);
        } catch (IllegalArgumentException invalid) {
            return null;
        }
        if (!("http".equalsIgnoreCase(actual.getScheme()) || "https".equalsIgnoreCase(actual.getScheme()))
                || actual.getUserInfo() != null || actual.getRawQuery() != null || actual.getRawFragment() != null) {
            return null;
        }
        String template = config.profile().publicUrlTemplate();
        if (template != null && !template.isBlank()) {
            int keyMarker = template.indexOf("{key}");
            if (keyMarker >= 0) {
                String prefix = template.substring(0, keyMarker)
                        .replace("{bucket}", config.bucketName())
                        .replace("{region}", config.region());
                String suffix = template.substring(keyMarker + "{key}".length());
                if (url.startsWith(prefix) && url.endsWith(suffix)) {
                    return decodePath(url.substring(prefix.length(), url.length() - suffix.length()));
                }
            }
        }
        if (config.customDomain() != null && !config.customDomain().isBlank()) {
            URI domain = URI.create(withScheme(config.customDomain()));
            String prefix = (domain.getRawPath() == null ? "" : domain.getRawPath()).replaceAll("/+$", "") + "/";
            if (sameOrigin(actual, domain) && actual.getRawPath().startsWith(prefix)) {
                return decodePath(actual.getRawPath().substring(prefix.length()));
            }
        }
        if (config.endpoint() == null || config.endpoint().isBlank()) return null;
        URI endpoint = URI.create(config.endpoint());
        if (sameOrigin(actual, endpoint)) {
            String path = decodePath(actual.getRawPath());
            String bucketPrefix = config.bucketName() + "/";
            return path.startsWith(bucketPrefix) ? path.substring(bucketPrefix.length()) : null;
        }
        String virtualHost = config.bucketName() + "." + endpoint.getHost();
        if (virtualHost.equalsIgnoreCase(actual.getHost())
                && actual.getScheme().equalsIgnoreCase(endpoint.getScheme())
                && effectivePort(actual) == effectivePort(endpoint)) return decodePath(actual.getRawPath());
        return null;
    }

    private String decodePath(String value) {
        if (value == null) return null;
        String path = value.startsWith("/") ? value.substring(1) : value;
        return URLDecoder.decode(path.replace("+", "%2B"), StandardCharsets.UTF_8);
    }

    private String withScheme(String value) {
        String trimmed = value.trim();
        return trimmed.startsWith("http://") || trimmed.startsWith("https://")
                ? trimmed : "https://" + trimmed;
    }

    private boolean sameOrigin(URI left, URI right) {
        return left.getScheme() != null && right.getScheme() != null
                && left.getScheme().equalsIgnoreCase(right.getScheme())
                && sameHost(left, right);
    }

    private boolean sameHost(URI left, URI right) {
        return left.getHost() != null && right.getHost() != null
                && left.getHost().equalsIgnoreCase(right.getHost())
                && effectivePort(left) == effectivePort(right);
    }

    private int effectivePort(URI uri) {
        if (uri.getPort() > 0) return uri.getPort();
        return "http".equalsIgnoreCase(uri.getScheme()) ? 80 : 443;
    }

    private String escapeLike(String value) {
        return value.replace("!", "!!").replace("%", "!%").replace("_", "!_");
    }

    private record ProjectMediaQuery(String sql, boolean projectScoped) { }
    private record ReferenceQuery(String sql) { }

    private static List<ProjectMediaQuery> projectQueries() {
        return List.of(
                new ProjectMediaQuery("SELECT cover_url, art_style_image_url, properties FROM afv_project WHERE id=?", true),
                new ProjectMediaQuery("SELECT cover_url, properties FROM afv_asset WHERE project_id=?", true),
                new ProjectMediaQuery("SELECT i.image_url, i.thumbnail_url, i.properties FROM afv_asset_item i JOIN afv_asset a ON a.id=i.asset_id WHERE a.project_id=?", true),
                new ProjectMediaQuery("SELECT ref_image_urls FROM afv_image_task WHERE project_id=?", true),
                new ProjectMediaQuery("SELECT i.image_url, i.thumbnail_url FROM afv_image_item i JOIN afv_image_task t ON t.id=i.task_id WHERE t.project_id=?", true),
                new ProjectMediaQuery("SELECT first_frame_image_url, last_frame_image_url, reference_image_urls, reference_video_urls, reference_audio_urls FROM afv_video_task WHERE project_id=?", true),
                new ProjectMediaQuery("SELECT i.video_url, i.cover_url, i.first_frame_url, i.last_frame_url FROM afv_video_item i JOIN afv_video_task t ON t.id=i.task_id WHERE t.project_id=?", true),
                new ProjectMediaQuery("SELECT e.composed_video_url FROM afv_storyboard_episode e JOIN afv_storyboard s ON s.id=e.storyboard_id WHERE s.project_id=?", true),
                new ProjectMediaQuery("SELECT i.image_url, i.reference_image_url, i.video_url, i.generated_image_url, i.first_frame_image_url, i.last_frame_image_url, i.generated_video_url, i.custom_data FROM afv_storyboard_item i JOIN afv_storyboard s ON s.id=i.storyboard_id WHERE s.project_id=?", true),
                new ProjectMediaQuery("SELECT file_url, payload_json, result_json, mapping_json FROM afv_outline_job WHERE project_id=?", true),
                new ProjectMediaQuery("SELECT s.result_json FROM afv_outline_step s JOIN afv_outline_job j ON j.id=s.job_id WHERE j.project_id=?", true)
        );
    }

    private static List<ReferenceQuery> referenceQueries() {
        return List.of(
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_project WHERE deleted=0 AND (cover_url LIKE ? ESCAPE '!' OR art_style_image_url LIKE ? ESCAPE '!' OR properties LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_asset WHERE deleted=0 AND (cover_url LIKE ? ESCAPE '!' OR properties LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_asset_item WHERE deleted=0 AND (image_url LIKE ? ESCAPE '!' OR thumbnail_url LIKE ? ESCAPE '!' OR properties LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_image_task WHERE deleted=0 AND ref_image_urls LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_image_item WHERE deleted=0 AND (image_url LIKE ? ESCAPE '!' OR thumbnail_url LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_video_task WHERE deleted=0 AND (first_frame_image_url LIKE ? ESCAPE '!' OR last_frame_image_url LIKE ? ESCAPE '!' OR reference_image_urls LIKE ? ESCAPE '!' OR reference_video_urls LIKE ? ESCAPE '!' OR reference_audio_urls LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_video_item WHERE deleted=0 AND (video_url LIKE ? ESCAPE '!' OR cover_url LIKE ? ESCAPE '!' OR first_frame_url LIKE ? ESCAPE '!' OR last_frame_url LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_storyboard_episode WHERE deleted=0 AND composed_video_url LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_storyboard_item WHERE deleted=0 AND (image_url LIKE ? ESCAPE '!' OR reference_image_url LIKE ? ESCAPE '!' OR video_url LIKE ? ESCAPE '!' OR generated_image_url LIKE ? ESCAPE '!' OR first_frame_image_url LIKE ? ESCAPE '!' OR last_frame_image_url LIKE ? ESCAPE '!' OR generated_video_url LIKE ? ESCAPE '!' OR custom_data LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_outline_job WHERE file_url LIKE ? ESCAPE '!' OR payload_json LIKE ? ESCAPE '!' OR result_json LIKE ? ESCAPE '!' OR mapping_json LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_outline_step WHERE result_json LIKE ? ESCAPE '!')"),
                // Global/user/system and Agent JSON references are intentionally included.
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM sys_user WHERE deleted=0 AND avatar LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_team WHERE deleted=0 AND logo LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_system_config WHERE deleted=0 AND (config_key LIKE ? ESCAPE '!' OR config_value LIKE ? ESCAPE '!' OR remark LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_agent_message WHERE deleted=0 AND (content LIKE ? ESCAPE '!' OR references_json LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_agent_event WHERE payload_json LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_agent_model_call_usage WHERE usage_json LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_agent_run WHERE agent_definition_snapshot_json LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_agent_state WHERE state_data LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_agent_workspace_entry WHERE deleted=0 AND (content_ref LIKE ? ESCAPE '!' OR payload LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_ai_model WHERE deleted=0 AND icon LIKE ? ESCAPE '!')"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_api_config WHERE deleted=0 AND (api_url LIKE ? ESCAPE '!' OR remark LIKE ? ESCAPE '!'))"),
                new ReferenceQuery("SELECT EXISTS(SELECT 1 FROM afv_agent_mcp_server WHERE deleted=0 AND (url LIKE ? ESCAPE '!' OR headers_json LIKE ? ESCAPE '!' OR query_params_json LIKE ? ESCAPE '!'))")
        );
    }

    private static final List<ProjectMediaQuery> PROJECT_MEDIA_QUERIES = projectQueries();
    private static final List<ReferenceQuery> REFERENCE_QUERIES = referenceQueries();
}
