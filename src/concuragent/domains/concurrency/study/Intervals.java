package cn.bugstack;

import java.io.IOException;
import java.security.MessageDigest;
import javax.servlet.*;
import javax.servlet.http.*;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.util.ContentCachingRequestWrapper;

// Identical lab transport observer in every group. No change to business classes.
@Component
public final class Intervals extends OncePerRequestFilter {
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        String id=request.getHeader("X-Trial");
        if(id==null || !id.matches("[0-9a-f]{32}")) { chain.doFilter(request,response); return; }
        ContentCachingRequestWrapper copy=new ContentCachingRequestWrapper(request,4096);
        long start=System.nanoTime();
        chain.doFilter(copy,response);
        long end=System.nanoTime();
        try {
            byte[] body=copy.getContentAsByteArray();
            String hash=String.format("%064x",new java.math.BigInteger(1,MessageDigest.getInstance("SHA-256").digest(body)));
            System.out.println("CA_INTERVAL "+System.getenv("CA_ATTEMPT")+" "+id+" "+Thread.currentThread().getId()
                +" "+start+" "+end+" "+hash+" "+response.getStatus()+" "+System.getenv("CCT_SEED")+" "+request.getRequestURI());
        } catch(java.security.NoSuchAlgorithmException ex) { throw new ServletException(ex); }
    }
}
