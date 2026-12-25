package demo

data class User(val name: String)

sealed class Result

object Registry

interface Repo

fun load(path: String): User = TODO()

private suspend fun fetch(): Int = 1
