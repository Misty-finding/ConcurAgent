package intake.sample;

public final class ScoreBook {
    int points;

    void recordPoint() {
        int prior = points;
        points = prior + 1;
    }

    void recordTogether() {
        synchronized (this) {
            recordPoint();
        }
    }

    static void complete(Thread worker) throws InterruptedException {
        worker.join();
    }

    public static void main(String[] args) throws InterruptedException {
        ScoreBook first = new ScoreBook();
        ScoreBook second = new ScoreBook();
        Runnable left;
        Runnable right;
        switch (args[0]) {
            case "c17" -> { first.recordPoint(); first.recordPoint(); return; }
            case "c42" -> { left = first::recordPoint; right = first::recordPoint; }
            case "c63" -> { left = first::recordTogether; right = first::recordTogether; }
            case "c81" -> { left = first::recordPoint; right = second::recordPoint; }
            default -> throw new IllegalArgumentException();
        }
        Thread a = new Thread(left);
        Thread b = new Thread(right);
        a.start();
        b.start();
        complete(a);
        complete(b);
    }
}
