package sample;

// Closed control: all application accesses and hand-offs occur in this class.
public final class ThreadCase {
    int value;
    volatile boolean published;

    void increment() {
        int previous = value;
        value = previous + 1;
    }

    void guarded() {
        synchronized (this) {
            increment();
        }
    }

    void handOff() {
        value = 1;
        published = true;
    }

    void receive() {
        if (published) value = 2;
    }

    // Declared control: each update must be serializable as a unit.
    void update(boolean nested) {
        int previous = value;
        if (!nested) {
            Thread worker = new Thread(() -> update(true));
            worker.start();
            await(worker);
        }
        value = previous + 1;
    }

    static void await(Thread worker) {
        try { worker.join(); }
        catch (InterruptedException e) { throw new IllegalStateException(e); }
    }

    public static void main(String[] args) {
        ThreadCase a = new ThreadCase();
        ThreadCase b = new ThreadCase();
        Runnable first = a::increment;
        Runnable second = a::increment;
        switch (args[0]) {
            case "plain", "limited", "gap" -> {}
            case "monitor" -> { first = a::guarded; second = a::guarded; }
            case "distinct" -> second = b::increment;
            case "publication" -> { first = a::handOff; second = a::receive; }
            case "region" -> { a.update(false); System.out.println(a.value); return; }
            default -> throw new IllegalArgumentException();
        }
        Thread one = new Thread(first);
        Thread two = new Thread(second);
        one.start();
        two.start();
        await(one);
        if (!args[0].equals("gap")) await(two);
        System.out.println(a.value + b.value);
    }
}
