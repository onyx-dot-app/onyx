import { commandProgramName } from "@/lib/timeline/chat/commandProgramName";

test.each([
  ["npm test", "npm"],
  ["cd web && npm run build", "npm"],
  ["FOO=1 sudo python3 -m pytest", "python3"],
  ["/usr/bin/git status", "git"],
  ["bash -lc 'cd /app && pytest -q'", "pytest"],
  ["ls -la | grep x", "ls"],
  ["sudo -u root python3 script.py", "python3"],
  ["sudo -n npm test", "npm"],
  ["env -i FOO=1 npm test", "npm"],
  ["'/opt/tools/run.sh' --fast", "run.sh"],
  // A quoted word with spaces has no single token to name.
  ['"/opt/my tools/run.sh" --fast', null],
  ["FOO='a b' npm test", null],
  // The shell rejects a command that leaves a quote open, so nothing ran.
  ['npm test --filter "unfinished', null],
  ["npm test --filter 'unfinished", null],
  ['npm test --filter "unit tests"', "npm"],
  ['echo "it\'s fine" && npm test', "echo"],
  ["", null],
  ["$(echo hi)", null],
])("%s runs %s", (command, program) => {
  expect(commandProgramName(command)).toBe(program);
});
