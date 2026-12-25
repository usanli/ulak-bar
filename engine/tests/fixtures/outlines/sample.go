package main

import "fmt"

type Server struct{}

func main() {
	fmt.Println("hi")
}

func (s *Server) Start() error {
	return nil
}

func (Server) Name() string { return "x" }

func Map[T any](xs []T) []T { return xs }
