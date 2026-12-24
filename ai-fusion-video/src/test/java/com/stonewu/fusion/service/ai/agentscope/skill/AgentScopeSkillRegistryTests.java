package com.stonewu.fusion.service.ai.agentscope.skill;

import com.stonewu.fusion.config.AgentScopeV2Properties;
import io.agentscope.core.skill.AgentSkill;
import io.agentscope.core.skill.repository.ClasspathSkillRepository;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

class AgentScopeSkillRegistryTests {

    @TempDir
    Path directory;

    @Test
    void readOnlyDocumentsUseRuntimePrecedenceAndTheExactCatalogDisplayName() throws Exception {
        Map<String, AgentScopeV2Properties.SkillRepository> repositories = new LinkedHashMap<>();
        for (String source : List.of("first", "second")) {
            Path root = directory.resolve(source);
            Path skill = root.resolve("same-skill/SKILL.md");
            Files.createDirectories(skill.getParent());
            Files.writeString(skill, "---\nname: same-skill\ndescription: " + source + " description\n---\n\n# " + source + " body\n保留完整正文\n");
            AgentScopeV2Properties.SkillRepository repository = new AgentScopeV2Properties.SkillRepository();
            repository.setLocation(root.toString());
            repositories.put(source, repository);
        }
        List<Path> before;
        try (var paths = Files.walk(directory)) { before = paths.sorted().toList(); }
        AgentScopeV2Properties properties = new AgentScopeV2Properties();
        properties.getSkills().setEnabled(true);
        properties.getSkills().setRepositories(repositories);
        properties.getSkills().setDisplayNames(Map.of("same-skill", "  配置显示名称  "));
        AgentScopeSkillRegistry registry = new AgentScopeSkillRegistry(properties);
        try {
            var runtime = registry.skills().getFirst();
            var document = registry.documents().getFirst();
            assertThat(registry.documents()).hasSize(1);
            assertThat(document.id()).isEqualTo(runtime.getSkillId());
            assertThat(document.content()).isEqualTo(runtime.getSkillContent()).contains("second body", "保留完整正文").doesNotContain("first body");
            assertThat(document.description()).isEqualTo("second description");
            assertThat(document.source()).isEqualTo("second");
            assertThat(document.displayName()).isEqualTo("配置显示名称").isEqualTo(registry.catalog().getFirst().displayName());
            try (var paths = Files.walk(directory)) { assertThat(paths.sorted().toList()).isEqualTo(before); }
            assertThat(Files.readString(directory.resolve("first/same-skill/SKILL.md"))).contains("first body");
            assertThat(Files.readString(directory.resolve("second/same-skill/SKILL.md"))).contains("second body");
        } finally { registry.destroy(); }
    }

    @Test
    void disabledRegistryDoesNotPublishAnIndependentCopyOfBundledDocuments() {
        AgentScopeV2Properties properties = new AgentScopeV2Properties();
        properties.getSkills().setEnabled(false);
        AgentScopeSkillRegistry registry = new AgentScopeSkillRegistry(properties);
        try { assertThat(registry.documents()).isEmpty(); }
        finally { registry.destroy(); }
    }

    @Test
    void acceptsClasspathRepositoryWithoutSkills() {
        AgentScopeV2Properties properties = new AgentScopeV2Properties();
        properties.getSkills().setEnabled(true);
        AgentScopeV2Properties.SkillRepository empty =
                new AgentScopeV2Properties.SkillRepository();
        empty.setLocation("classpath:agentscope/empty-skills");
        properties.getSkills().setRepositories(Map.of("empty", empty));

        AgentScopeSkillRegistry registry = new AgentScopeSkillRegistry(properties);
        try {
            assertThat(registry.enabled()).isTrue();
            assertThat(registry.repositories()).hasSize(1);
            assertThat(registry.skills()).isEmpty();
            assertThat(registry.catalog()).isEmpty();
        } finally {
            registry.destroy();
        }
    }

    @Test
    void loadsBundledSkillRepositoryFromConfiguration() {
        AgentScopeV2Properties properties = new AgentScopeV2Properties();
        properties.getSkills().setEnabled(true);
        AgentScopeV2Properties.SkillRepository bundled =
                new AgentScopeV2Properties.SkillRepository();
        bundled.setLocation("classpath:agentscope/skills");
        properties.getSkills().setRepositories(Map.of("bundled", bundled));
        properties.getSkills().setDisplayNames(Map.of(
                "test-skill", "测试技能"));

        AgentScopeSkillRegistry registry = new AgentScopeSkillRegistry(properties);
        try {
            assertThat(registry.enabled()).isTrue();
            assertThat(registry.repositories()).hasSize(1);
            AgentSkill skill = registry.repositories().getFirst()
                    .getSkill("test-skill");
            assertThat(skill.getName()).isEqualTo("test-skill");
            assertThat(skill.getDescription()).contains("测试");
            assertThat(skill.getSource()).isEqualTo("bundled");
            assertThat(registry.catalog()).filteredOn(reference -> reference.name().equals("test-skill"))
                    .singleElement().satisfies(reference -> {
                assertThat(reference.name()).isEqualTo("test-skill");
                assertThat(reference.displayName()).isEqualTo("测试技能");
            });
        } finally {
            registry.destroy();
        }
    }

    @Test
    void loadsProductionSkillAndSupportingFilesWithoutExternalProjectDirectory() throws Exception {
        // 同名测试资源目录优先于 main；只使用生产 classes 的资源根，模拟实际发布包。
        URL productionResources = AgentScopeSkillRegistry.class.getProtectionDomain().getCodeSource().getLocation();
        try (URLClassLoader resources = new URLClassLoader(new URL[]{productionResources}, null);
             ClasspathSkillRepository repository = new ClasspathSkillRepository(
                     "agentscope/skills", "bundled", resources) { }) {
            AgentSkill skill = repository.getSkill("video-outline-workflow");
            assertThat(skill.getName()).isEqualTo("video-outline-workflow");
            assertThat(skill.getSkillContent()).contains("两个独立功能");
            for (String name : List.of("video-outline-extract", "video-outline-replace")) {
                AgentSkill taskSkill = repository.getSkill(name);
                assertThat(taskSkill).as(name).isNotNull();
                assertThat(taskSkill.getName()).isEqualTo(name);
                assertThat(taskSkill.getSkillContent()).isNotBlank();
            }
            for (String file : List.of("SKILL.md", "references/experience-status.md",
                    "references/template-and-replacement.md", "scripts/count-words.mjs")) {
                try (var input = resources.getResourceAsStream("agentscope/skills/video-outline-workflow/" + file)) {
                    assertThat(input).as(file).isNotNull();
                    assertThat(input.readAllBytes()).as(file).isNotEmpty();
                }
            }
        }
    }
}
