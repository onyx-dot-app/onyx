package provider

import (
	"context"
	"testing"

	"github.com/hashicorp/terraform-plugin-testing/helper/resource"
)

func TestAccSettingsResource(t *testing.T) {
	var restore func()

	resource.Test(t, resource.TestCase{
		PreCheck: func() {
			testAccPreCheck(t)
			restore = snapshotSettingsFields(t)
			t.Cleanup(restore)
		},
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []resource.TestStep{
			{
				Config: `
resource "onyx_settings" "test" {
  company_name = "tf-acc-corp"
  auto_scroll  = true

  reasoning_override_enabled = false
  hide_provider_grouping     = true
}
`,
				Check: resource.ComposeAggregateTestCheckFunc(
					resource.TestCheckResourceAttr("onyx_settings.test", "reasoning_override_enabled", "false"),
					resource.TestCheckResourceAttr("onyx_settings.test", "hide_provider_grouping", "true"),
					resource.TestCheckResourceAttr("onyx_settings.test", "id", "settings"),
					resource.TestCheckResourceAttr("onyx_settings.test", "company_name", "tf-acc-corp"),
					resource.TestCheckResourceAttr("onyx_settings.test", "auto_scroll", "true"),
					// License-derived fields must be populated read-only.
					resource.TestCheckResourceAttrSet("onyx_settings.test", "tier"),
					resource.TestCheckResourceAttrSet("onyx_settings.test", "application_status"),
					resource.TestCheckNoResourceAttr("onyx_settings.test", "company_description"),
				),
			},
			{
				Config: `
resource "onyx_settings" "test" {
  company_name = "tf-acc-corp-renamed"
  auto_scroll  = false
}
`,
				Check: resource.ComposeAggregateTestCheckFunc(
					resource.TestCheckResourceAttr("onyx_settings.test", "company_name", "tf-acc-corp-renamed"),
					resource.TestCheckResourceAttr("onyx_settings.test", "auto_scroll", "false"),
				),
			},
			{
				ResourceName:            "onyx_settings.test",
				ImportState:             true,
				ImportStateId:           "settings",
				ImportStateVerify:       true,
				ImportStateVerifyIgnore: []string{"company_name", "auto_scroll"},
			},
		},
	})
}

func snapshotSettingsFields(t *testing.T) func() {
	t.Helper()
	c := testAccClient(t)
	before, err := c.GetSettings(context.Background())
	if err != nil {
		t.Fatalf("failed to snapshot settings: %v", err)
	}
	restore := map[string]any{
		"company_name":               before.CompanyName,
		"auto_scroll":                before.AutoScroll,
		"reasoning_override_enabled": before.ReasoningOverrideEnabled,
	}
	if before.HideProviderGrouping != nil {
		restore["hide_provider_grouping"] = *before.HideProviderGrouping
	}

	return func() {
		err := c.PatchSettings(context.Background(), restore)
		if err != nil {
			t.Errorf("settings restore failed: %v", err)
		}
	}
}
