<?php
namespace App;

abstract class Model {}

final class User extends Model {
    public function name() {}
    private static function make() {}
}

interface Jsonable {}

trait Loggable {}

function helper($x) {}
