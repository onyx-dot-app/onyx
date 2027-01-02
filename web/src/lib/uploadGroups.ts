import chunk from "lodash/chunk";

/** The server refuses a request with more files: the default `max_files` of
 * its form parser. */
export const MAX_FILES_PER_REQUEST = 1000;

/** The files in order, in groups that fit one request each. No files is one
 * empty group. */
export function groupFiles(files: File[]): File[][] {
  return files.length === 0 ? [[]] : chunk(files, MAX_FILES_PER_REQUEST);
}

/** The same rule as `is_zip_file` of the server. */
const isZip = (file: File) =>
  /^(application\/(zip|x-zip)|multipart\/x-zip)/.test(file.type) ||
  file.name.toLowerCase().endsWith(".zip");

/** Like `groupFiles`, but several groups start with the zip files. The server
 * allows one zip for each request, so it still refuses a second one. */
export function groupConnectorFiles(files: File[]): File[][] {
  if (files.length <= MAX_FILES_PER_REQUEST) return [files];
  return groupFiles([
    ...files.filter(isZip),
    ...files.filter((file) => !isZip(file)),
  ]);
}
