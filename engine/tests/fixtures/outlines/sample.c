#include <stdio.h>

struct point {
    int x;
};

static int add(int a, int b)
{
    return a + b;
}

char *dup(const char *s) {
    return 0;
}

int main(void)
{
    if (add(1, 2) > 0) {
        return 0;
    }
    int total = add(
        1, 2);
    printf("x");
    return 1;
}

enum color { RED, GREEN };
