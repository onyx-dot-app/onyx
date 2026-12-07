package tui

import "charm.land/lipgloss/v2"

const onyxLogo = `   ██████╗ ███╗   ██╗██╗   ██╗██╗  ██╗
  ██╔═══██╗████╗  ██║╚██╗ ██╔╝╚██╗██╔╝
  ██║   ██║██╔██╗ ██║ ╚████╔╝  ╚███╔╝
  ██║   ██║██║╚██╗██║  ╚██╔╝   ██╔██╗
  ╚██████╔╝██║ ╚████║   ██║   ██╔╝ ██╗
   ╚═════╝ ╚═╝  ╚═══╝   ╚═╝   ╚═╝  ╚═╝`

const tagline = "Your terminal interface for Onyx"
const splashHint = "Type a message to begin  ·  /help for commands"

func renderSplash(width, height int) string {
	logo := splashStyle.Render(onyxLogo)

	logoWidth := lipgloss.Width(logo)
	tag := lipgloss.NewStyle().Width(logoWidth).Align(lipgloss.Center).Render(
		taglineStyle.Render(tagline),
	)
	hint := lipgloss.NewStyle().Width(logoWidth).Align(lipgloss.Center).Render(
		hintStyle.Render(splashHint),
	)

	block := lipgloss.JoinVertical(lipgloss.Left, logo, "", tag, hint)

	return lipgloss.Place(width, height, lipgloss.Center, lipgloss.Center, block)
}
