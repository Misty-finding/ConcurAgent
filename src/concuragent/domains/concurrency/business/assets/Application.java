package cn.bugstack;

import java.util.Arrays;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.ComponentScan;
import org.springframework.context.annotation.FilterType;
import org.springframework.amqp.rabbit.listener.RabbitListenerEndpointRegistry;
import org.springframework.amqp.rabbit.connection.ConnectionFactory;
import org.springframework.scheduling.annotation.ScheduledAnnotationBeanPostProcessor;
import org.redisson.api.RedissonClient;

// Lab-only bootstrap. No scheduler, consumer or live DCC registration.
@SpringBootApplication
@ComponentScan(excludeFilters = @ComponentScan.Filter(type = FilterType.REGEX,
    pattern = {"cn[.]bugstack[.]trigger[.]((job|listener)[.].*|http[.]DCCController)",
               "cn[.]bugstack[.]wrench[.]dynamic[.].*"}))
public class Application {
    public static void main(String[] args) throws Exception {
        org.springframework.context.ConfigurableApplicationContext ctx = SpringApplication.run(Application.class, args);
        if (!ctx.getBeansOfType(ScheduledAnnotationBeanPostProcessor.class).isEmpty()
            || ctx.getBeansOfType(RabbitListenerEndpointRegistry.class).values().stream()
                .anyMatch(r -> !r.getListenerContainers().isEmpty())
            || Arrays.stream(ctx.getBeanDefinitionNames()).anyMatch(n ->
                n.endsWith("Job") || n.endsWith("TopicListener"))) {
            throw new IllegalStateException("background active");
        }
        ConnectionFactory mq = ctx.getBean(ConnectionFactory.class);
        if (!System.getenv("MQ_VHOST").equals(mq.getVirtualHost())) throw new IllegalStateException();
        mq.createConnection().close();
        try (java.sql.Connection db = ctx.getBean(javax.sql.DataSource.class).getConnection()) {
            if (!System.getenv("MYSQL_DATABASE").equals(db.getCatalog())) throw new IllegalStateException();
        }
        ctx.getBean(RedissonClient.class).getBucket("ready").set("ok");
        System.out.println("CA_READY scheduling=0 consumers=0");
    }
}
