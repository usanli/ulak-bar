import fs from "fs";

export function load(path) {
  return fs.readFileSync(path);
}

export default class Store {
  get(key) {}
}

async function* stream() {}

export const parse = (text) => JSON.parse(text);
const twice = async function (x) { return x * 2; };
let inc = n => n + 1;
var plain = 5;
