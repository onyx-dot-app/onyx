package cmd

import (
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	log "github.com/sirupsen/logrus"
	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/docker"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/paths"
)

// DBDumpOptions holds options for the db dump command.
type DBDumpOptions struct {
	Format string
	Schema string
	Output string
}

// NewDBDumpCommand creates the db dump command.
func NewDBDumpCommand() *cobra.Command {
	opts := &DBDumpOptions{}

	cmd := &cobra.Command{
		Use:   "dump [output-file]",
		Short: "Create a database snapshot",
		Long: `Create a database snapshot using pg_dump.

The snapshot is saved to the specified output file, or to the default
snapshots directory (~/.local/share/onyx-dev/snapshots/) if no file is specified.

Examples:
  ods db dump                           # Creates onyx_<timestamp>.dump in snapshots dir
  ods db dump mybackup.dump             # Creates mybackup.dump in snapshots dir
  ods db dump /path/to/backup.sql --format sql # Creates SQL at the specified path
  ods db dump --format sql              # Creates SQL format instead of custom format`,
		Args: cobra.MaximumNArgs(1),
		Run: func(cmd *cobra.Command, args []string) {
			if len(args) > 0 {
				opts.Output = args[0]
			}
			if err := runDBDump(opts); err != nil {
				log.Fatal(err)
			}
		},
	}

	cmd.Flags().StringVar(&opts.Format, "format", "custom", "Output format: 'custom' (pg_dump -Fc) or 'sql' (plain SQL)")
	cmd.Flags().StringVar(&opts.Schema, "schema", "", "Dump only a specific schema")

	return cmd
}

func runDBDump(opts *DBDumpOptions) error {
	ext := strings.ToLower(filepath.Ext(opts.Output))
	if ext == ".sql" && opts.Format != "sql" || ext == ".dump" && opts.Format != "custom" {
		return fatalErrorf("Output extension %s does not match dump format %q; use --format sql with .sql or --format custom with .dump", ext, opts.Format)
	}
	target, container, config, err := resolveDBContainerTarget()
	if err != nil {
		return err
	}
	log.Infof("Selected project %s, PostgreSQL container %s", target.Project, container)
	release, err := lockRuntimeTarget(target, false)
	if err != nil {
		return err
	}
	defer release()

	outputPath := determineOutputPath(opts.Output, opts.Format)

	// Ensure output directory exists.
	outputDir := filepath.Dir(outputPath)
	if err := os.MkdirAll(outputDir, 0755); err != nil {
		return fatalErrorf("Failed to create output directory: %w", err)
	}

	log.Infof("Dumping database '%s' to: %s", config.Database, outputPath)

	args := config.PgDumpArgs(opts.Format)
	if opts.Schema != "" {
		args = append(args, "-n", opts.Schema)
	}

	// Own-data stacks share one container, and a project lock serializes
	// only the commands of one database.
	containerTmpFile := "/tmp/onyx_dump_" + url.PathEscape(config.Database)
	args = append(args, "-f", containerTmpFile)

	env := config.Env()
	pgDumpArgs := append([]string{"pg_dump"}, args...)
	defer func() { _ = docker.Exec(container, "rm", "-f", containerTmpFile) }()
	if err := docker.ExecWithEnv(container, env, pgDumpArgs...); err != nil {
		return fatalErrorf("Failed to run pg_dump: %w", err)
	}
	if err := docker.CopyFromContainer(container, containerTmpFile, outputPath); err != nil {
		return fatalErrorf("Failed to copy dump file: %w", err)
	}

	if info, err := os.Stat(outputPath); err == nil {
		log.Infof("Dump completed successfully (%s)", humanizeBytes(info.Size()))
	} else {
		log.Info("Dump completed successfully")
	}
	return nil
}

func determineOutputPath(output string, format string) string {
	ext := ".dump"
	if format == "sql" {
		ext = ".sql"
	}

	if output == "" {
		timestamp := time.Now().Format("20060102_150405")
		filename := fmt.Sprintf("onyx_%s%s", timestamp, ext)
		return filepath.Join(paths.SnapshotsDir(), filename)
	}

	if filepath.Dir(output) == "." {
		return filepath.Join(paths.SnapshotsDir(), output)
	}

	return output
}

func humanizeBytes(bytes int64) string {
	const unit = 1024
	if bytes < unit {
		return fmt.Sprintf("%d B", bytes)
	}
	div, exp := int64(unit), 0
	for n := bytes / unit; n >= unit; n /= unit {
		div *= unit
		exp++
	}
	return fmt.Sprintf("%.1f %cB", float64(bytes)/float64(div), "KMGTPE"[exp])
}
