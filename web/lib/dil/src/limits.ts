// The budgets for what a model writes. Text is in characters. Past a budget the
// card fails, and the reader sees its source.
export const MAX_SOURCE_CHARACTERS = 32768;
export const MAX_TOKENS = 768;
export const MAX_LAYOUT_DEPTH = 24;
export const MAX_PROPERTIES = 20;
/** One expression, or one block of declarations. */
export const MAX_EXPRESSION_CHARACTERS = 4096;
export const MAX_EXPRESSION_DEPTH = 40;
export const MAX_EVALUATION_STEPS = 25000;
export const MAX_TEXT_CHARACTERS = 2048;
/** The items of one array, or the entries of one object. */
export const MAX_ITEMS = 240;
export const MAX_COMPONENTS = 960;
export const MAX_COMPUTATIONS = 4;
export const MAX_ACTIONS = 8;
export const MAX_OPTIONS = 24;
export const MAX_SERIES = 6;
export const MAX_SLICES = 12;
export const MAX_TASKS = 40;
export const MAX_HEATMAP_SIDE = 60;
export const MAX_TABLE_COLUMNS = 16;
export const MAX_TABLE_CELLS = 1200;

export const MAX_PROGRAM_CHARACTERS = 12288;
export const MAX_PROGRAM_INPUT_CHARACTERS = 32768;
export const MAX_PROGRAM_RESULT_CHARACTERS = 65536;
export const MAX_PROGRAM_RESULT_VALUES = 4096;
export const MAX_PROGRAM_RESULT_DEPTH = 10;
export const MAX_PROGRAM_KEY_CHARACTERS = 128;
export const MAX_PROGRAM_MS = 150;
export const MAX_PROGRAM_MEMORY_BYTES = 8 * 1024 * 1024;
export const MAX_PROGRAM_STACK_BYTES = 256 * 1024;
export const MAX_QUEUED_PROGRAMS = 24;

export const MAX_NUMBER = 1e18;
/** A drawing's coordinate or a drag range's end, in drawing units. */
export const MAX_COORDINATE = 100000;
export const MAX_SLIDER_STEPS = 1e6;
export const MIN_TIMELINE_MS = 250;
export const MAX_TIMELINE_MS = 120000;
export const MAX_UNIT_CHARACTERS = 24;
export const MAX_CHART_TYPE_CHARACTERS = 24;
export const MAX_DECIMALS = 10;
export const MAX_AXIS_STEPS = 12;
/** The height of a drawing over its width, and the reverse. */
export const MAX_DRAWING_HEIGHT_RATIO = 4;
export const MAX_DRAWING_WIDTH_RATIO = 20;
