import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.stmt.Statement;
import com.github.javaparser.ast.expr.MethodCallExpr;
import java.nio.file.Paths;
import java.util.stream.Collectors;

// Produce only top-level statement anchors, never model-provided Java.
class Catalog {
    public static void main(String[] args) throws Exception {
        for (String file : args) {
            boolean entry = file.endsWith("MarketTradeController.java");
            MethodDeclaration method = StaticJavaParser.parse(Paths.get(file))
                .findAll(MethodDeclaration.class).stream()
                .filter(m -> m.getNameAsString().equals("lockMarketPayOrder"))
                .reduce((a, b) -> { throw new IllegalStateException(); }).get();
            var statements = method.getBody().get().getStatements();
            Statement target = entry ? statements.get(0) : statements.stream()
                .filter(s -> s.isExpressionStmt() && s.asExpressionStmt().getExpression()
                    .isMethodCallExpr() && s.asExpressionStmt().getExpression()
                    .asMethodCallExpr().getNameAsString().equals("lockOutTradeNo"))
                .reduce((a, b) -> { throw new IllegalStateException(); }).get();
            String calls = method.findAll(MethodCallExpr.class).stream()
                .map(MethodCallExpr::getNameAsString).distinct().sorted().collect(Collectors.joining(","));
            System.out.println((entry ? "entry" : "lock") + " " + target.getBegin().get().line + " " + calls);
        }
    }
}
