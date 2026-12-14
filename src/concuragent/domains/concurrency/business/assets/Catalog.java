import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.expr.FieldAccessExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.NameExpr;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.Set;
import java.util.stream.Collectors;

// 只输出标识符和位置，绝不执行输入工程。调用与字段是语法候选，不作运行时绑定推断。
class Catalog {
    private static ClassOrInterfaceDeclaration owner(String file) throws Exception {
        var source = StaticJavaParser.parse(Path.of(file));
        var name = source.getPrimaryTypeName().orElseThrow();
        var type = source.getClassByName(name).orElseThrow();
        if (!file.endsWith("/" + type.getFullyQualifiedName().orElseThrow().replace('.', '/') + ".java")) {
            throw new IllegalArgumentException("class path mismatch");
        }
        return type;
    }

    private static void describe(ClassOrInterfaceDeclaration type, String name, String mark) {
        var matches = type.getMethodsByName(name);
        if (matches.size() != 1) throw new IllegalArgumentException("method missing or overloaded");
        MethodDeclaration method = matches.get(0);
        int anchor = 0;
        if (!mark.equals("candidate")) {
            var statements = method.getBody().orElseThrow().getStatements();
            var target = mark.equals("entry") ? statements.get(0) : statements.stream()
                .filter(s -> s.isExpressionStmt() && s.asExpressionStmt().getExpression()
                    .isMethodCallExpr() && s.asExpressionStmt().getExpression()
                    .asMethodCallExpr().getNameAsString().equals("lockOutTradeNo"))
                .reduce((a, b) -> { throw new IllegalStateException(); }).orElseThrow();
            anchor = target.getBegin().orElseThrow().line;
        }

        Set<String> names = new HashSet<>();
        method.findAll(NameExpr.class).forEach(n -> names.add(n.getNameAsString()));
        method.findAll(FieldAccessExpr.class).forEach(f -> names.add(f.getNameAsString()));
        String fields = type.getFields().stream().flatMap(f -> f.getVariables().stream())
            .filter(v -> names.contains(v.getNameAsString()))
            .map(v -> v.getNameAsString() + "@" + v.getBegin().orElseThrow().line)
            .collect(Collectors.joining(","));
        String sites = method.findAll(MethodCallExpr.class).stream()
            .map(c -> c.getNameAsString() + "@" + c.getName().getBegin().orElseThrow().line)
            .collect(Collectors.joining(","));
        System.out.println(String.join("\t", mark, String.valueOf(anchor), type.getNameAsString(), name,
            String.valueOf(method.getBegin().orElseThrow().line),
            String.valueOf(method.getEnd().orElseThrow().line), sites, fields.isEmpty() ? "-" : fields));
    }

    public static void main(String[] args) throws Exception {
        describe(owner(args[0]), "lockMarketPayOrder", "entry");
        describe(owner(args[1]), "lockMarketPayOrder", "lock");
        var repository = owner(args[2]);
        for (String method : new String[]{"lockOutTradeNo", "queryMarketPayOrderEntityByOutTradeNo",
                                         "lockMarketPayOrder"}) {
            describe(repository, method, "candidate");
        }
    }
}
