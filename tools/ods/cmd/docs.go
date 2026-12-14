package cmd

import (
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	log "github.com/sirupsen/logrus"
	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/childproc"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/docs"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/openapi"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/paths"
)

// NewDocsCommand creates the parent docs command.
func NewDocsCommand() *cobra.Command {
	cmd := &cobra.Command{
		Use:   "docs",
		Short: "Build and check the documentation site",
		Long: `Build and check the Mintlify documentation site in documentation/.

Examples:
  ods docs generate                     # Build the logos, icons and openapi.json
  ods docs check                        # Generate, then run mint validate and mint broken-links
  ods docs connector-grid --check       # Fail when the connector grid snippet is stale
  ods docs combine versions/ site/      # Combine one docs tree per release into one site`,
	}

	cmd.AddCommand(NewDocsCombineCommand())
	cmd.AddCommand(NewDocsConnectorGridCommand())
	cmd.AddCommand(NewDocsGenerateCommand())
	cmd.AddCommand(NewDocsCheckCommand())

	return cmd
}

// NewDocsCombineCommand creates the docs combine command.
func NewDocsCombineCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "combine <versions_dir> <out_dir>",
		Short: "Combine the docs of several releases into one site",
		Long: `Combine the documentation/ trees of several releases into one Mintlify site.

<versions_dir> holds one documentation/ tree per release, in folders named vX.Y.
The newest version goes at the site root, so its URLs do not change. Each older
version goes under its own folder (for example v5.1/) and shows in the version
picker. <out_dir> must not exist.`,
		Args: cobra.ExactArgs(2),
		Run: func(cmd *cobra.Command, args []string) {
			versions, err := docs.Combine(args[0], args[1])
			if err != nil {
				log.Fatalf("Failed to combine the docs: %v", err)
			}
			log.Infof("Combined %s into %s", strings.Join(versions, ", "), args[1])
		},
	}
}

// NewDocsConnectorGridCommand creates the docs connector-grid command.
func NewDocsConnectorGridCommand() *cobra.Command {
	var check bool
	cmd := &cobra.Command{
		Use:   "connector-grid",
		Short: "Generate the connector logo grid snippet",
		Long: `Generate documentation/` + docs.ConnectorGridPath + ` from the Supported
Connectors navigation in docs.json.

Each connector gets one logo tile. A navigation subgroup gets one tile that
links to its first page. Microsoft 365 is different: each of its product pages
gets a tile. With --check, the command fails when the snippet is stale.`,
		Args: cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			current, err := runDocsConnectorGrid(check, os.Stdout)
			if err != nil {
				log.Fatal(err)
			}
			if !current {
				os.Exit(1)
			}
		},
	}
	cmd.Flags().BoolVar(&check, "check", false, "fail when the snippet is stale instead of writing it")
	return cmd
}

func runDocsConnectorGrid(check bool, stdout io.Writer) (bool, error) {
	root, err := paths.GitRoot()
	if err != nil {
		return false, fatalErrorf("Failed to find git root: %v", err)
	}
	connectors, current, err := docs.UpdateConnectorGrid(filepath.Join(root, "documentation"), check)
	if err != nil {
		return false, fatalErrorf("Failed to build the connector grid: %v", err)
	}
	switch {
	case !current:
		_, _ = fmt.Fprintf(stdout, "%s is stale; run ods docs connector-grid\n", docs.ConnectorGridPath)
	case !check:
		_, _ = fmt.Fprintf(stdout, "wrote %s (%d connectors)\n", docs.ConnectorGridPath, connectors)
	}
	return current, nil
}

// NewDocsGenerateCommand creates the docs generate command.
func NewDocsGenerateCommand() *cobra.Command {
	var check bool
	cmd := &cobra.Command{
		Use:   "generate",
		Short: "Build the docs files that are not in git",
		Long: `Build the docs files that are not in git: the SVGs rendered from
web/lib/opal, and the public OpenAPI spec. Run it before mint dev, mint
validate, or a publish.

Requirements:
  - bun, with the web dependencies installed (cd web && bun install)
  - Python with onyx[backend] installed (use the project venv)

With --check, only the SVGs are checked, and the command fails when one is stale.`,
		Args: cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			root, err := paths.GitRoot()
			if err != nil {
				log.Fatalf("Failed to find git root: %v", err)
			}
			if err := runDocsGenerate(root, check); err != nil {
				log.Fatal(err)
			}
		},
	}
	cmd.Flags().BoolVar(&check, "check", false, "check the generated SVGs instead of writing them, and skip the OpenAPI spec")
	return cmd
}

// NewDocsCheckCommand creates the docs check command.
func NewDocsCheckCommand() *cobra.Command {
	return &cobra.Command{
		Use:   "check",
		Short: "Generate the docs, then validate them and their links",
		Long: `Run the docs checks that CI runs: ods docs generate, then mint validate and
mint broken-links in documentation/.

Requirements:
  - The requirements of ods docs generate
  - The Mintlify CLI (npm install --global mint)`,
		Args: cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			root, err := paths.GitRoot()
			if err != nil {
				log.Fatalf("Failed to find git root: %v", err)
			}
			if err := runDocsGenerate(root, false); err != nil {
				log.Fatal(err)
			}
			docsDir := filepath.Join(root, "documentation")
			childproc.Run(docsCommand(docsDir, "mint", "validate"), "mint validate")
			childproc.Run(docsCommand(docsDir, "mint", "broken-links"), "mint broken-links")
		},
	}
}

// runDocsGenerate runs each bun step through childproc, which exits with the
// step's code when it fails. Only the OpenAPI steps return an error, so the
// schema temp dir is always removed.
func runDocsGenerate(root string, check bool) error {
	web := filepath.Join(root, "web")
	docsDir := filepath.Join(root, "documentation")

	if _, err := os.Stat(filepath.Join(web, "lib", "opal", "dist", "root.css")); err != nil {
		childproc.Run(docsCommand(web, "bun", "run", "--cwd", "lib/shared", "build:tokens"), "bun")
		childproc.Run(docsCommand(web, "bun", "lib/opal/scripts/bundle-css.mjs"), "bun")
	}
	svgArgs := []string{"lib/opal/scripts/export-svgs.tsx", filepath.Join(docsDir, "scripts", "generated_assets.json"), docsDir}
	if check {
		svgArgs = append(svgArgs, "--check")
	}
	childproc.Run(docsCommand(web, "bun", svgArgs...), "bun")
	if check {
		return nil
	}

	tmp, err := os.MkdirTemp("", "ods-docs-openapi-")
	if err != nil {
		return err
	}
	defer func() { _ = os.RemoveAll(tmp) }()
	tagged := filepath.Join(tmp, "tagged.json")
	if err := openapi.RunScript([]string{"schema", "-o", filepath.Join(tmp, "openapi.json"), "--tagged-for-docs", tagged}); err != nil {
		return fatalErrorf("Failed to generate the OpenAPI schema: %v", err)
	}
	python, err := openapi.FindPythonBinary()
	if err != nil {
		return err
	}
	transform := docsCommand(filepath.Join(root, "backend"), python, "scripts/transform_openapi_for_docs.py",
		"-i", tagged, "-o", filepath.Join(docsDir, filepath.FromSlash(docs.Spec)))
	transform.Stdout, transform.Stderr = os.Stdout, os.Stderr
	if err := transform.Run(); err != nil {
		return fatalErrorf("Failed to transform the OpenAPI schema for the docs: %v", err)
	}
	return nil
}

func docsCommand(dir, name string, args ...string) *exec.Cmd {
	c := exec.Command(name, args...)
	c.Dir = dir
	return c
}
