# What the agent of an automation run reads about the page that the
# automation refreshes. It names operations, not tools: a tool's name depends
# on the model's tool family and on code mode.
PAGE_REFRESH_RUN_CONTEXT = """
This is a run of an automation that refreshes the hosted page "{name}" (library file {library_file_id}, now at version {version}).
- Load the hosted-page skill first: it has the steps of such a run.
- Copy the page's newest version into the working directory, put the new data in it, and check it as the hosted-page skill says.
- Then publish the file as the page's new version, with the operation that publishes this automation's page. Give it the version that you copied as the expected current version.
- The run is a success only when it publishes a new version of this page. If you cannot get the new data, say why and publish nothing.
- This run cannot host a page, and it cannot add a version to another hosted page.
""".strip()
