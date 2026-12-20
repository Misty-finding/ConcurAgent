final class CA_PROBE {
    private static final java.util.Map<String, Integer> counts = new java.util.HashMap<>();
    private static long reserved;
    static void hit(String token) {
        String site = token.substring(0, token.indexOf(':'));
        boolean disturb = token.endsWith(":MARK_CCT");
        String attempt=System.getenv("CA_ATTEMPT");
        String seed=System.getenv("CCT_SEED");
        long tid=Thread.currentThread().getId();
        int n;
        int requested=0, granted=0;
        String decision="disabled";
        synchronized(CA_PROBE.class) {
            n=counts.merge(site, 1, Integer::sum);
            if(disturb) {
                if(seed==null || seed.equals("-")) throw new IllegalStateException();
                long input=Long.parseLong(seed)^((long)site.hashCode()<<32)^tid^(n*2654435761L);
                requested=new java.util.Random(input).nextInt(1001);
                if(n>16) decision="skipped_site_cap";
                else if(requested<200) decision="yield";
                else if(reserved+requested>8000) decision="skipped_budget";
                else {
                    reserved+=requested;
                    granted=requested;
                    decision="delay";
                }
            }
        }
        long start=System.nanoTime();
        if(granted>0) java.util.concurrent.locks.LockSupport.parkNanos(granted*1000L);
        if(decision.equals("yield")) Thread.yield();
        long elapsed=System.nanoTime()-start;
        System.out.println("CA_HIT "+attempt+" "+site+" "+tid+" "+n+" "+seed+" "+
            decision+" "+requested+" "+granted+" "+elapsed+" "+Thread.currentThread().isInterrupted());
    }
}
