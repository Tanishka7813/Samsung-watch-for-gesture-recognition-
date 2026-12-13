package com.predict.watchgesture

import java.io.File
import java.nio.file.Files
import org.junit.Assert.assertEquals
import org.junit.Test

class BackupsTest {
    @Test fun deletesEveryOldBackupButNotTheCurrentOneOrOtherFiles() {
        val dir = Files.createTempDirectory("files").toFile()
        val names = listOf("imu_20261213_130029.csv", "imu_20261213_134409.csv", "imu_20261213_134409_b.csv",
                           "imu_20261213_140000.csv", "notes.txt", "imu_backup.csv")
        names.forEach { File(dir, it).writeText("x") }
        val current = File(dir, "imu_20261213_140000.csv")
        val stale = Backups.stale(dir.listFiles()!!.toList(), keep = current).map { it.name }.sorted()
        assertEquals(listOf("imu_20261213_130029.csv", "imu_20261213_134409.csv", "imu_20261213_134409_b.csv"), stale)
    }
}
