package sample;

/** All workers share a single instance. The harness supplies CounterProbe. */
public final class CounterService {
    private int value;

    public void increment() {
        int previous = value;
        CounterProbe.afterRead();
        value = previous + 1;
    }

    public int value() {
        return value;
    }
}
