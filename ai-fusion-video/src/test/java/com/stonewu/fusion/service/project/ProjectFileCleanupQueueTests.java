package com.stonewu.fusion.service.project;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.io.TempDir;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class ProjectFileCleanupQueueTests {
    @TempDir Path root;
    @BeforeEach void useRealRoot() throws IOException { root = root.toRealPath(); }

    @Test void removesOnlyTheSelectedJobAndRepeatedCleanupIsSafe() throws Exception {
        Path removed = Files.createDirectories(root.resolve("job-one/work/deep"));
        Files.writeString(removed.resolve("video.mp4"), "large media fixture");
        Path preserved = Files.createDirectories(root.resolve("job-two"));
        Files.writeString(preserved.resolve("video.mp4"), "other project");
        var plan = new ProjectFileCleanupQueue.Directory(root.toString(), "job-one");
        ProjectFileCleanupQueue.deleteDirectory(plan);
        ProjectFileCleanupQueue.deleteDirectory(plan);
        assertThat(root.resolve("job-one")).doesNotExist();
        assertThat(preserved.resolve("video.mp4")).hasContent("other project");
    }

    @Test void refusesRootAndTraversal() {
        for (String invalid : new String[] {".", "../other", root.toString()}) {
            assertThatThrownBy(() -> ProjectFileCleanupQueue.deleteDirectory(
                    new ProjectFileCleanupQueue.Directory(root.toString(), invalid)))
                    .isInstanceOf(IOException.class);
        }
        assertThat(root).isDirectory();
    }

    @Test void rejectsSymlinkAncestorWithoutDeletingDestination() throws Exception {
        Path actual = Files.createDirectories(root.resolve("actual/job"));
        Files.writeString(actual.resolve("video.mp4"), "preserved");
        Files.createSymbolicLink(root.resolve("link"), root.resolve("actual"));
        assertThatThrownBy(() -> ProjectFileCleanupQueue.deleteDirectory(
                new ProjectFileCleanupQueue.Directory(root.toString(), "link/job")))
                .isInstanceOf(IOException.class);
        assertThat(actual.resolve("video.mp4")).hasContent("preserved");
    }

    @Test void nestedSymlinkIsRemovedWithoutFollowingIt() throws Exception {
        Path protectedFile = Files.writeString(root.resolve("outside.txt"), "preserved");
        Path job = Files.createDirectory(root.resolve("job"));
        Files.createSymbolicLink(job.resolve("link"), protectedFile);
        ProjectFileCleanupQueue.deleteDirectory(new ProjectFileCleanupQueue.Directory(root.toString(), "job"));
        assertThat(job).doesNotExist();
        assertThat(protectedFile).hasContent("preserved");
    }
}
