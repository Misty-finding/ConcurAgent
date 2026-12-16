import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import javax.tools.*;

// Parse only. Never resolve classpaths, run processors or load project classes.
class Scan extends TreePathScanner<Void,Void> {
    CompilationUnitTree unit;
    SourcePositions positions;
    String path, owner, method;
    int depth;
    void row(Tree t, String kind, String name) {
        if(!method.equals("-") && !method.matches("(lockMarketPayOrder|settlementMarketPayOrder|lockOutTradeNo|unlockOutTradeNo|queryMarketPayOrderEntityByOutTradeNo)\\(.*")) return;
        long start=positions.getStartPosition(unit,t), end=positions.getEndPosition(unit,t);
        if(start<0 || end<=start) throw new IllegalStateException();
        System.out.println(String.join("\t", path,owner,method,kind,name,
            ""+start,""+end,""+depth));
    }
    public Void visitClass(ClassTree t,Void v) {
        if (!(getCurrentPath().getParentPath().getLeaf() instanceof CompilationUnitTree)) return null;
        owner=(unit.getPackageName()==null?"":unit.getPackageName()+".")+t.getSimpleName();
        method="-";
        return super.visitClass(t,v);
    }
    public Void visitMethod(MethodTree t,Void v) {
        if(t.getBody()==null || t.getReturnType()==null) return null;
        method=t.getName()+"("+String.join(",",t.getParameters().stream()
          .map(p->p.getType().toString().replaceAll("\\s+","")).toList())+")";
        for(var a:t.getModifiers().getAnnotations()) row(a,"annotation",a.getAnnotationType().toString());
        row(t,"method",t.getModifiers().getFlags().contains(javax.lang.model.element.Modifier.SYNCHRONIZED)?"monitor":"-");
        super.visitMethod(t,v);
        method="-";
        return null;
    }
    public Void visitVariable(VariableTree t,Void v) {
        if(method.equals("-")) row(t,"field",t.getName().toString());
        return super.visitVariable(t,v);
    }
    public Void visitMethodInvocation(MethodInvocationTree t,Void v) {
        if(!method.equals("-")) row(t,"call",t.getMethodSelect().toString().replaceAll("\\s+","").replaceAll(".*\\.",""));
        return super.visitMethodInvocation(t,v);
    }
    public Void visitLambdaExpression(LambdaExpressionTree t,Void v) {
        if(!method.equals("-")) row(t,"unresolved","lambda");
        return null;
    }
    public Void visitBlock(BlockTree b, Void v){
        if(!method.equals("-")) for(var t:b.getStatements()){
            switch(t.getKind()){
                case EXPRESSION_STATEMENT, IF, TRY, SYNCHRONIZED, RETURN, THROW ->
                    row(t,"site",t.getKind().toString());
                default -> {}
            }
        }
        return super.visitBlock(b,v);
    }
    public Void scan(Tree t,Void v){
        if(t instanceof ForLoopTree || t instanceof WhileLoopTree || t instanceof DoWhileLoopTree || t instanceof EnhancedForLoopTree){
            depth++; super.scan(t,v);depth--;return null;
        }
        return super.scan(t,v);
    }
    public static void main(String[] args) throws Exception {
        var compiler=ToolProvider.getSystemJavaCompiler();
        try(var fm=compiler.getStandardFileManager(null,Locale.ROOT,StandardCharsets.UTF_8)){
            for(String arg:Arrays.copyOfRange(args,1,args.length)){
                var diagnostics=new DiagnosticCollector<JavaFileObject>();
                var task=(JavacTask)compiler.getTask(null,fm,diagnostics,List.of("-proc:none","--release","17"),
                    null,fm.getJavaFileObjects(Path.of(args[0],arg)));
                var scan=new Scan();
                scan.path=arg;
                scan.unit=task.parse().iterator().next();
                if(!diagnostics.getDiagnostics().isEmpty()) throw new IllegalArgumentException();
                scan.positions=Trees.instance(task).getSourcePositions();
                scan.scan(scan.unit,null);
            }
        }
    }
}
