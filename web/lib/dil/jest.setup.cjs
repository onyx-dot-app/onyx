// The sandbox stops a program by the clock. In tests the clock moves one step
// each time it is read, so an endless loop still stops, and a slow machine
// does not stop a short program.
let time = 0;
performance.now = () => ++time;
