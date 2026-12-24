package com.stonewu.fusion.service.project;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.entity.storage.StorageConfig;
import com.stonewu.fusion.service.storage.S3ClientFactory;
import com.stonewu.fusion.service.storage.S3StorageConfigResolver;
import com.stonewu.fusion.service.storage.StorageConfigService;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/** Real media-reference SQL runs only against a newly created, isolated local schema. */
@EnabledIfSystemProperty(named = "history.mysql.url", matches = ".+")
class ProjectMediaCleanupServiceMysqlTests {

    @TempDir
    Path tempDir;

    @Test
    void validatesEveryReferenceQueryAndPreservesSharedJsonMedia() throws Exception {
        String endpoint = System.getProperty("history.mysql.url");
        assertThat(endpoint).matches("jdbc:mysql://127\\.0\\.0\\.1:[0-9]+/");
        String schema = "project_media_" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        String user = System.getProperty("history.mysql.username", "root");
        String password = System.getProperty("history.mysql.password", "");
        JdbcTemplate admin = new JdbcTemplate(new DriverManagerDataSource(endpoint, user, password));
        admin.execute("CREATE DATABASE `" + schema + "` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci");
        try {
            DriverManagerDataSource dataSource = new DriverManagerDataSource(endpoint + schema, user, password);
            Flyway.configure().dataSource(dataSource).locations("classpath:db/migration").load().migrate();
            JdbcTemplate jdbc = new JdbcTemplate(dataSource);
            StorageConfigService configs = mock(StorageConfigService.class);
            when(configs.getDefaultConfig()).thenReturn(StorageConfig.builder()
                    .id(1L).type("local").basePath(tempDir.toString()).build());
            when(configs.getEnabledList()).thenReturn(List.of());
            ProjectMediaCleanupService service = new ProjectMediaCleanupService(jdbc, new ObjectMapper(),
                    configs, mock(S3StorageConfigResolver.class), mock(S3ClientFactory.class));
            Path file = Files.writeString(tempDir.resolve("cover_%!.png"), "shared image");
            String mediaUrl = "/media/cover_%!.png";
            jdbc.update("INSERT INTO afv_project(id,name,owner_type,owner_id,cover_url) VALUES (9001,'delete-me',1,7,?)", mediaUrl);
            jdbc.update("INSERT INTO afv_project(id,name,owner_type,owner_id,properties) VALUES (9002,'keep-me',1,7,?)",
                    new ObjectMapper().writeValueAsString(Map.of("image", mediaUrl)));

            List<ProjectMediaCleanupService.Descriptor> descriptors = service.collect(9001L);
            assertThat(descriptors).hasSize(1);
            jdbc.update("DELETE FROM afv_project WHERE id=9001");
            assertThat(service.deleteIfUnreferenced(descriptors.getFirst())).isFalse();
            assertThat(file).exists();

            jdbc.update("DELETE FROM afv_project WHERE id=9002");
            assertThat(service.deleteIfUnreferenced(descriptors.getFirst())).isTrue();
            assertThat(file).doesNotExist();
        } finally {
            admin.execute("DROP DATABASE `" + schema + "`");
        }
    }
}
