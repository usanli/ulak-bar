export interface Options {
  name: string;
}

export type Id = string | number;

export enum Color { Red, Green }

export abstract class Base {}

export function build(opts: Options): Id {
  return opts.name;
}

export const make: Factory = (o) => o;
