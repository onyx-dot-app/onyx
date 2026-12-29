# What the agent of an automation run reads about the page that the
# automation refreshes. It names operations, not tools: a tool's name depends
# on the model's tool family and on code mode.
PAGE_REFRESH_RUN_CONTEXT = """
This is a run of an automation that refreshes the hosted page "{name}" (library file {library_file_id}, now at version {version}).
- Load the hosted-page skill first: it has the steps of such a run.
- If the page shows data from its saved data, read the value, and write the new data with the revision that the read gave. Publish no version for that.
- Else copy the page's newest version into the working directory with the operation that copies a hosted page, put the new data in it, and check it as the hosted-page skill says. Then publish the file as the page's new version, with the operation that publishes this automation's page. Give it the version that you copied as the expected current version.
- The run is a success only when it writes this page's saved data or publishes a new version of this page. If you cannot get the new data, say why, and write and publish nothing.
- This run cannot host a page. It cannot add a version to another hosted page, or read or write the saved data of another one.
""".strip()
