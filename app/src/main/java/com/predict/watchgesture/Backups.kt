package com.predict.watchgesture

import java.io.File

/** Which backup files the watch may delete after the laptop confirmed a saved session. */
object Backups {
    private val NAME = Regex("""imu_\d{8}_\d{6}(_b)?\.csv""")

    /** Every recording backup (imu_*.csv) except the one being written now. Other files are never touched. */
    fun stale(files: List<File>, keep: File): List<File> =
        files.filter { it.isFile && NAME.matches(it.name) && it.absoluteFile != keep.absoluteFile }
}
