pub struct Config {
    name: String,
}

pub(crate) fn load(path: &str) -> Config {
    todo!()
}

pub async fn fetch() {}

enum Mode { A, B }

pub trait Run {
    fn run(&self);
}

impl Run for Config {
    fn run(&self) {}
}

impl<T> Wrapper<T> {
    fn new() {}
}

mod util;

type Id = u32;
