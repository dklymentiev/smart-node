<?php

declare(strict_types=1);

namespace DOCI\Tests\Unit;

use PHPUnit\Framework\TestCase;

require_once __DIR__ . '/../../lib/render.php';

/**
 * Unit tests for get_recent_files() in lib/render.php: DOCI_RECENT_SKIP.
 */
class RecentFilesTest extends TestCase
{
    private const FILES = ['keep/a.md', 'noise/b.md', 'noise-not/c.md', 'stats/reports/d.md'];

    private string $dir;

    protected function setUp(): void
    {
        $this->dir = sys_get_temp_dir() . '/doci-recent-' . bin2hex(random_bytes(6));
        foreach (self::FILES as $f) {
            mkdir(dirname("$this->dir/$f"), 0777, true);
            file_put_contents("$this->dir/$f", "# T\n");
        }
    }

    protected function tearDown(): void
    {
        putenv('DOCI_RECENT_SKIP');
        foreach (self::FILES as $f) {
            unlink("$this->dir/$f");
        }
        foreach (['keep', 'noise', 'noise-not', 'stats/reports', 'stats', ''] as $d) {
            rmdir("$this->dir/$d");
        }
    }

    /** @return string[] */
    private function paths(): array
    {
        $paths = array_column(get_recent_files($this->dir), 'path');
        sort($paths);
        return $paths;
    }

    public function testNothingIsSkippedByDefault(): void
    {
        putenv('DOCI_RECENT_SKIP');
        $this->assertSame(['keep/a', 'noise-not/c', 'noise/b', 'stats/reports/d'], $this->paths());
    }

    public function testListedFoldersAreSkipped(): void
    {
        putenv('DOCI_RECENT_SKIP=noise/, stats/reports');
        $this->assertSame(['keep/a', 'noise-not/c'], $this->paths());
    }
}
