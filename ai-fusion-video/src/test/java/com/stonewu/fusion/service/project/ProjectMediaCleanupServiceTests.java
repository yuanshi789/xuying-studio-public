package com.stonewu.fusion.service.project;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.entity.storage.StorageConfig;
import com.stonewu.fusion.service.storage.ResolvedS3StorageConfig;
import com.stonewu.fusion.service.storage.S3ClientFactory;
import com.stonewu.fusion.service.storage.S3StorageConfigResolver;
import com.stonewu.fusion.service.storage.StorageConfigService;
import com.stonewu.fusion.service.storage.StorageProviderProfile;
import com.stonewu.fusion.service.storage.StorageProviderRegistry;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.jdbc.core.JdbcTemplate;
import software.amazon.awssdk.services.s3.S3Client;
import software.amazon.awssdk.services.s3.model.DeleteObjectRequest;
import software.amazon.awssdk.services.s3.model.CommonPrefix;
import software.amazon.awssdk.services.s3.model.ListObjectsV2Request;
import software.amazon.awssdk.services.s3.model.ListObjectsV2Response;
import software.amazon.awssdk.services.s3.model.S3Object;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class ProjectMediaCleanupServiceTests {

    @TempDir
    Path tempDir;

    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final StorageConfigService storageConfigs = mock(StorageConfigService.class);
    private final S3StorageConfigResolver s3Configs = mock(S3StorageConfigResolver.class);
    private final S3ClientFactory s3Clients = mock(S3ClientFactory.class);
    private final ProjectMediaCleanupService service = new ProjectMediaCleanupService(
            jdbc, new ObjectMapper(), storageConfigs, s3Configs, s3Clients);

    @Test
    void deletesUnreferencedLocalRegularFile() throws Exception {
        Path base = Files.createDirectory(tempDir.resolve("media"));
        Path media = Files.createDirectories(base.resolve("images")).resolve("cover.png");
        Files.writeString(media, "image");

        ProjectMediaCleanupService.Descriptor descriptor = new ProjectMediaCleanupService.Descriptor(
                null, base.toString(), "images/cover.png", "/media/images/cover.png");

        assertThat(service.deleteIfUnreferenced(descriptor)).isTrue();
        assertThat(media).doesNotExist();
    }

    @Test
    void keepsMediaWhenAnotherRowReferencesIt() throws Exception {
        Path base = Files.createDirectory(tempDir.resolve("media"));
        Path media = Files.writeString(base.resolve("cover.png"), "image");
        when(jdbc.queryForObject(anyString(), eq(Integer.class), any(Object[].class))).thenReturn(1);

        ProjectMediaCleanupService.Descriptor descriptor = new ProjectMediaCleanupService.Descriptor(
                null, base.toString(), "cover.png", "/media/cover.png");

        assertThat(service.deleteIfUnreferenced(descriptor)).isFalse();
        assertThat(media).exists();
    }

    @Test
    void bindsOnePatternForEveryPlaceholderInReferenceQuery() throws Exception {
        Path base = Files.createDirectory(tempDir.resolve("media"));
        Path media = Files.writeString(base.resolve("cover.png"), "image");
        doAnswer(invocation -> {
            String sql = invocation.getArgument(0);
            if (sql.contains("FROM afv_asset_item")) {
                Object[] parameters = (Object[]) invocation.getRawArguments()[2];
                assertThat(parameters).hasSize(3);
                assertThat(parameters[0]).isEqualTo(parameters[1]);
                assertThat(parameters[1]).isEqualTo(parameters[2]);
                return 1;
            }
            return 0;
        }).when(jdbc).queryForObject(anyString(), eq(Integer.class), any(Object[].class));

        ProjectMediaCleanupService.Descriptor descriptor = new ProjectMediaCleanupService.Descriptor(
                null, base.toString(), "cover.png", "/media/cover.png");

        assertThat(service.deleteIfUnreferenced(descriptor)).isFalse();
        assertThat(media).exists();
    }

    @Test
    void keepsMediaAndPropagatesReferenceScanFailureForRetry() throws Exception {
        Path base = Files.createDirectory(tempDir.resolve("media"));
        Path media = Files.writeString(base.resolve("cover.png"), "image");
        when(jdbc.queryForObject(anyString(), eq(Integer.class), any(Object[].class)))
                .thenThrow(new IllegalStateException("database unavailable"));

        assertThatThrownBy(() -> service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                null, base.toString(), "cover.png", "/media/cover.png")))
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("database unavailable");
        assertThat(media).exists();
    }

    @Test
    void refusesTraversalDirectoriesAndSymlinks() throws Exception {
        Path base = Files.createDirectory(tempDir.resolve("media"));
        Path outside = Files.writeString(tempDir.resolve("outside.png"), "image");
        Path directory = Files.createDirectory(base.resolve("directory"));
        Path link = Files.createSymbolicLink(base.resolve("linked.png"), outside);
        Path directoryLink = Files.createSymbolicLink(base.resolve("linked-directory"), tempDir);
        for (String key : List.of("../outside.png", "..\\outside.png", "%2e%2e/outside.png", "directory",
                "linked.png", "linked-directory/outside.png")) {
            assertThat(service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                    null, base.toString(), key, "/media/" + key))).as(key).isFalse();
        }
        assertThat(outside).exists();
        assertThat(directory).isDirectory();
        assertThat(Files.isSymbolicLink(link)).isTrue();
        assertThat(Files.isSymbolicLink(directoryLink)).isTrue();
    }

    @Test
    void absentLocalFileIsAlreadyCleaned() {
        assertThat(service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                null, tempDir.toString(), "missing.png", "/media/missing.png"))).isTrue();
    }

    @Test
    void refusesLocalDescriptorWithDifferentUrl() throws Exception {
        Path file = Files.writeString(tempDir.resolve("cover.png"), "image");
        assertThat(service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                null, tempDir.toString(), "cover.png", "https://external.example/cover.png"))).isFalse();
        assertThat(file).exists();
    }

    @Test
    void collectsNestedJsonMediaAndDeduplicatesReferences() {
        when(storageConfigs.getDefaultConfig()).thenReturn(StorageConfig.builder()
                .id(2L).type("local").basePath(tempDir.toString()).build());
        when(jdbc.queryForList(anyString(), any(Object[].class))).thenReturn(List.of(Map.of(
                "properties", "{\"images\":[\"/media/images/cover.png\", {\"url\":\"/media/images/cover.png\"}]}")));

        assertThat(service.collect(7L)).containsExactly(new ProjectMediaCleanupService.Descriptor(
                2L, tempDir.toString(), "images/cover.png", "/media/images/cover.png"));
    }

    @Test
    void collectsLocalOutlineProjectFilesWithoutFollowingSymlinks() throws Exception {
        Path project = Files.createDirectories(tempDir.resolve("outline/7/29/evidence"));
        Path frame = Files.writeString(project.resolve("frame.jpg"), "frame");
        Path outside = Files.writeString(tempDir.resolve("outside.jpg"), "outside");
        Files.createSymbolicLink(project.resolve("outside.jpg"), outside);
        when(storageConfigs.getDefaultConfig()).thenReturn(StorageConfig.builder()
                .id(2L).type("local").basePath(tempDir.toString()).build());
        when(storageConfigs.getEnabledList()).thenReturn(List.of());

        assertThat(service.collect(29L)).containsExactly(new ProjectMediaCleanupService.Descriptor(
                null, tempDir.toString(), "outline/7/29/evidence/frame.jpg",
                "/media/outline/7/29/evidence/frame.jpg"));
        assertThat(frame).exists();
        assertThat(outside).exists();
    }

    @Test
    void cleansDirectoryButPreservesSharedMediaAndNeverFollowsSymlinks() throws Exception {
        Path directory = Files.createDirectories(tempDir.resolve("outline/7/29/results"));
        Path shared = Files.writeString(directory.resolve("shared.xlsx"), "shared");
        Path obsolete = Files.writeString(directory.resolve("obsolete.xlsx"), "obsolete");
        Path outside = Files.writeString(tempDir.resolve("outside.xlsx"), "outside");
        Path link = Files.createSymbolicLink(directory.resolve("link.xlsx"), outside);
        when(jdbc.queryForObject(anyString(), eq(Integer.class), any(Object[].class))).thenAnswer(invocation -> {
            Object[] parameters = (Object[]) invocation.getRawArguments()[2];
            return parameters[0].toString().contains("shared.xlsx") ? 1 : 0;
        });

        service.deleteLocalDirectoryIfUnreferenced(tempDir, tempDir.resolve("outline/7/29"));

        assertThat(shared).exists();
        assertThat(obsolete).doesNotExist();
        assertThat(outside).exists();
        assertThat(Files.isSymbolicLink(link)).isTrue();
    }

    @Test
    void removesDirectoryAfterAllUnreferencedFilesAreGone() throws Exception {
        Path directory = Files.createDirectories(tempDir.resolve("outline/7/29/results"));
        Files.writeString(directory.resolve("obsolete.xlsx"), "obsolete");

        service.deleteLocalDirectoryIfUnreferenced(tempDir, tempDir.resolve("outline/7/29"));

        assertThat(tempDir.resolve("outline/7/29")).doesNotExist();
        assertThat(tempDir.resolve("outline/7")).isDirectory();
    }

    @Test
    void refusesDirectoryOutsideMediaRoot() {
        assertThatThrownBy(() -> service.deleteLocalDirectoryIfUnreferenced(tempDir, tempDir.getParent()))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void enumeratesOnlyProjectS3PrefixesWithPaginationAndIncludesSupersededExports() {
        StorageConfig config = StorageConfig.builder().id(9L).type("s3").build();
        ResolvedS3StorageConfig resolved = new ResolvedS3StorageConfig(
                config, new StorageProviderRegistry().get("generic_s3"), "generic_s3",
                "https://s3.example.com", "bucket", "ak", "sk", "us-east-1", "us-east-1",
                "app", null, true, false, "WHEN_REQUIRED");
        S3Client client = mock(S3Client.class);
        when(storageConfigs.getEnabledList()).thenReturn(List.of(config));
        when(s3Configs.resolve(config)).thenReturn(resolved);
        when(s3Clients.getClient(resolved)).thenReturn(client);
        when(client.listObjectsV2(any(ListObjectsV2Request.class))).thenAnswer(invocation -> {
            ListObjectsV2Request request = invocation.getArgument(0);
            assertThat(request.bucket()).isEqualTo("bucket");
            if (request.prefix().equals("app/outline/")) {
                assertThat(request.delimiter()).isEqualTo("/");
                return ListObjectsV2Response.builder().commonPrefixes(
                        CommonPrefix.builder().prefix("app/outline/7/").build(),
                        CommonPrefix.builder().prefix("app/outline/other/").build()).isTruncated(false).build();
            }
            assertThat(request.prefix()).isEqualTo("app/outline/7/29/");
            if (request.continuationToken() == null) {
                return ListObjectsV2Response.builder().contents(
                        S3Object.builder().key("app/outline/7/29/results/old.xlsx").build(),
                        S3Object.builder().key("app/outline/7/290/results/other.xlsx").build())
                        .isTruncated(true).nextContinuationToken("page-2").build();
            }
            assertThat(request.continuationToken()).isEqualTo("page-2");
            return ListObjectsV2Response.builder().contents(
                    S3Object.builder().key("app/outline/7/29/evidence/video.mp4").build()).isTruncated(false).build();
        });

        assertThat(service.collect(29L)).extracting(ProjectMediaCleanupService.Descriptor::key)
                .containsExactly("app/outline/7/29/results/old.xlsx", "app/outline/7/29/evidence/video.mp4");
    }

    @Test
    void escapesLiteralWildcardsInReferenceSearch() {
        doAnswer(invocation -> {
            String sql = invocation.getArgument(0);
            Object[] parameters = (Object[]) invocation.getRawArguments()[2];
            assertThat(sql).contains("ESCAPE '!'");
            assertThat(parameters).containsOnly("%/media/cover!_!%!!.png%");
            return 1;
        }).when(jdbc).queryForObject(anyString(), eq(Integer.class), any(Object[].class));

        assertThat(service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                null, tempDir.toString(), "cover_%!.png", "/media/cover_%!.png"))).isFalse();
    }

    @Test
    void ignoresArbitraryExternalUrlsDuringCollection() {
        when(jdbc.queryForList(anyString(), any(Object[].class))).thenReturn(
                List.of(Map.of("cover_url", "https://external.example/cover.png")));
        when(jdbc.queryForList(anyString())).thenReturn(List.of());
        when(storageConfigs.getEnabledList()).thenReturn(List.of());

        assertThat(service.collect(7L)).isEmpty();
    }

    @Test
    void deletesOnlyExactOwnedS3Object() {
        StorageConfig config = StorageConfig.builder()
                .id(9L).type("s3").provider("generic_s3")
                .bucketName("bucket").accessKey("ak").secretKey("sk").build();
        StorageProviderProfile profile = new StorageProviderRegistry().get("generic_s3");
        ResolvedS3StorageConfig resolved = new ResolvedS3StorageConfig(
                config, profile, "generic_s3", "https://s3.example.com", "bucket",
                "ak", "sk", "us-east-1", "us-east-1", null, null, true, false, "WHEN_REQUIRED");
        S3Client client = mock(S3Client.class);
        when(storageConfigs.getById(9L)).thenReturn(config);
        when(s3Configs.resolve(config)).thenReturn(resolved);
        when(s3Clients.getClient(resolved)).thenReturn(client);

        ProjectMediaCleanupService.Descriptor descriptor = new ProjectMediaCleanupService.Descriptor(
                9L, null, "images/cover.png", "https://s3.example.com/bucket/images/cover.png", ProjectMediaCleanupService.StorageIdentity.from(resolved));

        assertThat(service.deleteIfUnreferenced(descriptor)).isTrue();
        verify(client).deleteObject(any(DeleteObjectRequest.class));
    }

    @Test
    void rejectsS3DescriptorWhoseUrlDoesNotResolveToItsKey() {
        StorageConfig config = StorageConfig.builder()
                .id(9L).type("s3").provider("generic_s3")
                .bucketName("bucket").accessKey("ak").secretKey("sk").build();
        StorageProviderProfile profile = new StorageProviderRegistry().get("generic_s3");
        ResolvedS3StorageConfig resolved = new ResolvedS3StorageConfig(
                config, profile, "generic_s3", "https://s3.example.com", "bucket",
                "ak", "sk", "us-east-1", "us-east-1", null, null, true, false, "WHEN_REQUIRED");
        S3Client client = mock(S3Client.class);
        when(storageConfigs.getById(9L)).thenReturn(config);
        when(s3Configs.resolve(config)).thenReturn(resolved);
        when(s3Clients.getClient(resolved)).thenReturn(client);

        ProjectMediaCleanupService.Descriptor descriptor = new ProjectMediaCleanupService.Descriptor(
                9L, null, "images/other.png", "https://s3.example.com/bucket/images/cover.png", ProjectMediaCleanupService.StorageIdentity.from(resolved));

        assertThat(service.deleteIfUnreferenced(descriptor)).isFalse();
        verify(client, never()).deleteObject(any(DeleteObjectRequest.class));
    }

    @Test
    void propagatesS3FailureSoCleanupCanRetry() {
        StorageConfig config = StorageConfig.builder()
                .id(9L).type("s3").provider("generic_s3")
                .bucketName("bucket").accessKey("ak").secretKey("sk").build();
        StorageProviderProfile profile = new StorageProviderRegistry().get("generic_s3");
        ResolvedS3StorageConfig resolved = new ResolvedS3StorageConfig(
                config, profile, "generic_s3", "https://s3.example.com", "bucket",
                "ak", "sk", "us-east-1", "us-east-1", null, null, true, false, "WHEN_REQUIRED");
        S3Client client = mock(S3Client.class);
        when(storageConfigs.getById(9L)).thenReturn(config);
        when(s3Configs.resolve(config)).thenReturn(resolved);
        when(s3Clients.getClient(resolved)).thenReturn(client);
        when(client.deleteObject(any(DeleteObjectRequest.class))).thenThrow(new IllegalStateException("S3 unavailable"));

        assertThatThrownBy(() -> service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                9L, null, "images/cover.png", "https://s3.example.com/bucket/images/cover.png", ProjectMediaCleanupService.StorageIdentity.from(resolved))))
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("S3 unavailable");
    }

    @Test
    void parsesCustomDomainPathPrefixWithoutDeletingDifferentKey() {
        StorageConfig config = StorageConfig.builder().id(9L).type("s3").build();
        StorageProviderProfile profile = new StorageProviderRegistry().get("generic_s3");
        ResolvedS3StorageConfig resolved = new ResolvedS3StorageConfig(
                config, profile, "generic_s3", "https://s3.example.com", "bucket",
                "ak", "sk", "us-east-1", "us-east-1", null, "https://cdn.example.com/media", true, false, "WHEN_REQUIRED");
        S3Client client = mock(S3Client.class);
        when(storageConfigs.getById(9L)).thenReturn(config);
        when(s3Configs.resolve(config)).thenReturn(resolved);
        when(s3Clients.getClient(resolved)).thenReturn(client);

        assertThat(service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                9L, null, "images/cover.png", "https://cdn.example.com/media/images/cover.png", ProjectMediaCleanupService.StorageIdentity.from(resolved)))).isTrue();
        verify(client).deleteObject(DeleteObjectRequest.builder().bucket("bucket").key("images/cover.png").build());
        assertThat(service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                9L, null, "images/cover.png", "https://cdn.example.com/images/cover.png", ProjectMediaCleanupService.StorageIdentity.from(resolved)))).isFalse();
    }

    @Test
    void refusesChangedOrMissingS3IdentityEvenWhenPublicDomainMatches() {
        StorageConfig config = StorageConfig.builder().id(9L).type("s3").build();
        ResolvedS3StorageConfig resolved = new ResolvedS3StorageConfig(
                config, new StorageProviderRegistry().get("generic_s3"), "generic_s3",
                "https://s3.example.com", "new-bucket", "rotated-ak", "rotated-sk", "us-east-1", "us-east-1",
                null, "https://cdn.example.com/media", true, false, "WHEN_REQUIRED");
        when(storageConfigs.getById(9L)).thenReturn(config);
        when(s3Configs.resolve(config)).thenReturn(resolved);
        ProjectMediaCleanupService.StorageIdentity oldBucket = new ProjectMediaCleanupService.StorageIdentity(
                "https://s3.example.com", "old-bucket", "https://cdn.example.com/media");
        ProjectMediaCleanupService.StorageIdentity oldPath = new ProjectMediaCleanupService.StorageIdentity(
                "https://s3.example.com", "new-bucket", "https://cdn.example.com/previous");
        ProjectMediaCleanupService.StorageIdentity oldEndpoint = new ProjectMediaCleanupService.StorageIdentity(
                "https://previous.example.com", "new-bucket", "https://cdn.example.com/media");
        for (var identity : new ProjectMediaCleanupService.StorageIdentity[]{oldBucket, oldPath, oldEndpoint, null}) {
            assertThatThrownBy(() -> service.deleteIfUnreferenced(new ProjectMediaCleanupService.Descriptor(
                    9L, null, "cover.png", "https://cdn.example.com/media/cover.png", identity)))
                    .isInstanceOf(IllegalStateException.class).hasMessageContaining("identity changed or missing");
        }
        verify(s3Clients, never()).getClient(any());
    }
}
