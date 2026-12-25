package demo;

public class Sample {
    private static final int LIMIT = compute(3);

    public static void main(String[] args) {
        run();
    }

    protected Map<String, Integer> counts(int n) {
        return null;
    }
}

interface Shape {}

public enum Mode { A, B }

public record Point(int x, int y) {}
