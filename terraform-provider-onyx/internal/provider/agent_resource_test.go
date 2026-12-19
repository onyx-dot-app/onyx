package provider

import (
	"context"
	"fmt"
	"regexp"
	"testing"

	"github.com/hashicorp/terraform-plugin-testing/helper/acctest"
	"github.com/hashicorp/terraform-plugin-testing/helper/resource"
	"github.com/hashicorp/terraform-plugin-testing/terraform"
)

// An action for the agent to hold, so tool_ids is exercised against a real id
// rather than a literal.
const agentDependencies = `
resource "onyx_custom_tool" "agent" {
  name       = "tf-acc-agent-action"
  definition = jsonencode({
    openapi = "3.0.0"
    info = {
      title       = "Weather"
      description = "Looks up the weather"
    }
    servers = [{ url = "https://api.example.com" }]
    paths = {
      "/weather" = {
        get = {
          operationId = "getWeather"
          summary     = "Get the current weather"
          responses   = { "200" = { description = "ok" } }
        }
      }
    }
  })
}
`

func TestAccAgentResource(t *testing.T) {
	// Agent names are unique across the deployment and a delete only leaves a
	// tombstone, so a run that dies before its cleanup would block every later
	// run on the name. A per-run name keeps the suite repeatable.
	name := acctest.RandomWithPrefix("tf-acc-agent")

	resource.Test(t, resource.TestCase{
		PreCheck:                 func() { testAccPreCheck(t) },
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		CheckDestroy:             testAccCheckAgentDestroyed(t),
		Steps: []resource.TestStep{
			{
				Config: agentDependencies + `
resource "onyx_agent" "test" {
  name          = "` + name + `"
  description   = "Answers support questions"
  system_prompt = "You are a support agent. Be brief."
  task_prompt   = "Answer using the handbook."
  tool_ids      = [onyx_custom_tool.agent.id]
  is_listed     = false

  # Onyx ignores this on an update, so changing it in the next step proves
  # the follow-up call to the display-priority endpoint runs.
  display_priority = 5

  starter_messages = [
    {
      name    = "Refunds"
      message = "How do refunds work?"
    },
    {
      name    = "Shipping"
      message = "How long does shipping take?"
    },
  ]
}
`,
				Check: resource.ComposeAggregateTestCheckFunc(
					resource.TestCheckResourceAttr("onyx_agent.test", "name", name),
					resource.TestCheckResourceAttr("onyx_agent.test", "description", "Answers support questions"),
					resource.TestCheckResourceAttr("onyx_agent.test", "system_prompt", "You are a support agent. Be brief."),
					resource.TestCheckResourceAttr("onyx_agent.test", "task_prompt", "Answer using the handbook."),
					resource.TestCheckResourceAttr("onyx_agent.test", "is_public", "true"),
					// A new agent is always listed, so this proves the
					// follow-up call to the listed endpoint ran.
					resource.TestCheckResourceAttr("onyx_agent.test", "is_listed", "false"),
					resource.TestCheckResourceAttr("onyx_agent.test", "installation_policy", "AVAILABLE"),
					resource.TestCheckResourceAttr("onyx_agent.test", "display_priority", "5"),
					resource.TestCheckResourceAttr("onyx_agent.test", "builtin_agent", "false"),
					resource.TestCheckResourceAttr("onyx_agent.test", "tool_ids.#", "1"),
					resource.TestCheckResourceAttr("onyx_agent.test", "starter_messages.#", "2"),
					resource.TestCheckResourceAttr("onyx_agent.test", "starter_messages.0.name", "Refunds"),
					resource.TestCheckResourceAttrSet("onyx_agent.test", "id"),
					// Optional collections left unset must stay null, or every
					// plan would report a change back to null.
					resource.TestCheckNoResourceAttr("onyx_agent.test", "document_set_ids.#"),
					resource.TestCheckNoResourceAttr("onyx_agent.test", "users.#"),
					resource.TestCheckNoResourceAttr("onyx_agent.test", "groups.#"),
					resource.TestCheckNoResourceAttr("onyx_agent.test", "icon_name"),
				),
			},
			{
				// A full-replace update: rename, drop the description and the
				// task prompt, detach the action, drop the starter messages,
				// and list it again.
				Config: agentDependencies + `
resource "onyx_agent" "test" {
  name          = "` + name + `-renamed"
  system_prompt = "You are a support agent. Be thorough."
  tool_ids      = []
  is_listed     = true
  installation_policy = "DEFAULT"
  icon_name     = "user"

  display_priority = 2
}
`,
				Check: resource.ComposeAggregateTestCheckFunc(
					resource.TestCheckResourceAttr("onyx_agent.test", "name", name+"-renamed"),
					resource.TestCheckResourceAttr("onyx_agent.test", "description", ""),
					resource.TestCheckResourceAttr("onyx_agent.test", "system_prompt", "You are a support agent. Be thorough."),
					resource.TestCheckResourceAttr("onyx_agent.test", "task_prompt", ""),
					resource.TestCheckResourceAttr("onyx_agent.test", "is_listed", "true"),
					resource.TestCheckResourceAttr("onyx_agent.test", "display_priority", "2"),
					// Featuring an agent needs agent-management permission.
					resource.TestCheckResourceAttr("onyx_agent.test", "installation_policy", "DEFAULT"),
					resource.TestCheckResourceAttr("onyx_agent.test", "icon_name", "user"),
					resource.TestCheckResourceAttr("onyx_agent.test", "tool_ids.#", "0"),
					// Dropped from the configuration rather than emptied, so
					// it goes back to null. Checking a count of "0" would not
					// prove that: the helper treats "0" and absent alike.
					resource.TestCheckNoResourceAttr("onyx_agent.test", "starter_messages.#"),
				),
			},
			{
				ResourceName:      "onyx_agent.test",
				ImportState:       true,
				ImportStateVerify: true,
			},
		},
	})
}

// Agent names are unique, and a create that lands on a live name is refused
// rather than quietly taking the agent over.
func TestAccAgentResourceRejectsADuplicateName(t *testing.T) {
	name := acctest.RandomWithPrefix("tf-acc-duplicate")

	resource.Test(t, resource.TestCase{
		PreCheck:                 func() { testAccPreCheck(t) },
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		CheckDestroy:             testAccCheckAgentDestroyed(t),
		Steps: []resource.TestStep{
			{
				Config: `
resource "onyx_agent" "first" {
  name = "` + name + `"
}
`,
			},
			{
				Config: `
resource "onyx_agent" "first" {
  name = "` + name + `"
}

resource "onyx_agent" "second" {
  name = "` + name + `"
}
`,
				ExpectError: regexp.MustCompile(`(?s)already exists`),
			},
		},
	})
}

func testAccCheckAgentDestroyed(t *testing.T) resource.TestCheckFunc {
	return func(state *terraform.State) error {
		c := testAccClient(t)
		for name, rs := range state.RootModule().Resources {
			if rs.Type != "onyx_agent" {
				continue
			}
			id, err := parseIDString(rs.Primary.ID)
			if err != nil {
				return err
			}
			_, found, err := c.LookupAgent(context.Background(), id)
			if err != nil {
				return fmt.Errorf("unexpected error reading %s after destroy: %w", name, err)
			}
			if found {
				return fmt.Errorf("%s (id %d) still exists after destroy", name, id)
			}
		}
		return nil
	}
}
