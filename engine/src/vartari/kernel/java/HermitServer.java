import java.io.BufferedReader;
import java.io.File;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.lang.management.ManagementFactory;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

import org.semanticweb.HermiT.Configuration;
import org.semanticweb.HermiT.Reasoner;
import org.semanticweb.owlapi.apibinding.OWLManager;
import org.semanticweb.owlapi.io.StringDocumentSource;
import org.semanticweb.owlapi.model.IRI;
import org.semanticweb.owlapi.model.OWLAxiom;
import org.semanticweb.owlapi.model.OWLEntity;
import org.semanticweb.owlapi.model.OWLOntology;
import org.semanticweb.owlapi.model.OWLOntologyManager;
import org.semanticweb.owlapi.util.SimpleIRIMapper;
import uk.ac.manchester.cs.owlapi.modularity.ModuleType;
import uk.ac.manchester.cs.owlapi.modularity.SyntacticLocalityModuleExtractor;

public final class HermitServer {
    private static final String RDF_TYPE = "<http://www.w3.org/1999/02/22-rdf-syntax-ns#type>";
    private static final String OWL_ONTOLOGY = "<http://www.w3.org/2002/07/owl#Ontology>";
    private static final String OWL_IMPORTS = "<http://www.w3.org/2002/07/owl#imports>";
    private static final double NANOS_PER_MS = 1_000_000.0;

    private final OWLOntologyManager manager = OWLManager.createOWLOntologyManager();
    private OWLOntology tbox;
    private long checkCounter;

    public static void main(String[] args) throws IOException {
        long jvmStartToMainMs = System.currentTimeMillis() - ManagementFactory.getRuntimeMXBean().getStartTime();
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        PrintWriter out = new PrintWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8), false);
        HermitServer server = new HermitServer();
        Map<String, Object> ready = new LinkedHashMap<>();
        ready.put("op", "ready");
        ready.put("jvm_start_to_main_ms", (double) jvmStartToMainMs);
        ready.put("available_processors", (double) Runtime.getRuntime().availableProcessors());
        ready.put("java_version", System.getProperty("java.version"));
        reply(out, ready);
        String line;
        while ((line = in.readLine()) != null) {
            if (line.isBlank()) {
                continue;
            }
            Map<String, Object> response;
            try {
                Map<String, Object> request = Json.parseObject(line);
                Object op = request.get("op");
                if ("quit".equals(op)) {
                    break;
                }
                response = server.handle(request);
            } catch (Throwable error) {
                response = new LinkedHashMap<>();
                response.put("error", error.getClass().getName() + ": " + error.getMessage());
            }
            reply(out, response);
        }
    }

    private static void reply(PrintWriter out, Map<String, Object> response) {
        out.println(Json.write(response));
        out.flush();
    }

    private Map<String, Object> handle(Map<String, Object> request) throws Exception {
        String op = (String) request.get("op");
        if ("load_tbox".equals(op)) {
            return loadTbox((String) request.get("path"));
        }
        if ("check".equals(op)) {
            return check(request);
        }
        throw new IllegalArgumentException("unknown op " + op);
    }

    private Map<String, Object> loadTbox(String path) throws Exception {
        if (tbox != null) {
            throw new IllegalStateException("the TBox is already loaded");
        }
        long started = System.nanoTime();
        File file = new File(path);
        tbox = manager.loadOntologyFromOntologyDocument(file);
        IRI tboxIri = tbox.getOntologyID().getOntologyIRI();
        if (tboxIri == null) {
            throw new IllegalStateException("the TBox has no ontology IRI, so data documents cannot import it");
        }
        manager.addIRIMapper(new SimpleIRIMapper(tboxIri, IRI.create(file)));
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("op", "load_tbox");
        response.put("axioms", (double) tbox.getAxiomCount());
        response.put("ontology_iri", tboxIri.toString());
        Map<String, Object> ms = new LinkedHashMap<>();
        ms.put("load", (System.nanoTime() - started) / NANOS_PER_MS);
        response.put("ms", ms);
        return response;
    }

    private Map<String, Object> check(Map<String, Object> request) throws Exception {
        if (tbox == null) {
            throw new IllegalStateException("load_tbox must come first");
        }
        String mode = (String) request.get("mode");
        List<String> seeds = new ArrayList<>();
        Object seedValue = request.get("seeds");
        if (seedValue instanceof List<?> list) {
            for (Object seed : list) {
                seeds.add((String) seed);
            }
        }
        Map<String, Object> ms = new LinkedHashMap<>();
        long loadStarted = System.nanoTime();
        IRI documentIri = IRI.create("urn:vartari-check:" + (++checkCounter));
        String header = "<" + documentIri + "> " + RDF_TYPE + " " + OWL_ONTOLOGY + " .\n"
            + "<" + documentIri + "> " + OWL_IMPORTS + " <" + tbox.getOntologyID().getOntologyIRI() + "> .\n";
        String body = request.get("body") instanceof String inline
            ? inline
            : Files.readString(new File((String) request.get("nt")).toPath(), StandardCharsets.UTF_8);
        OWLOntology data = manager.loadOntologyFromOntologyDocument(new StringDocumentSource(header + body, documentIri));
        ms.put("load", (System.nanoTime() - loadStarted) / NANOS_PER_MS);
        OWLOntology target = data;
        OWLOntology module = null;
        long extractStarted = System.nanoTime();
        if ("star".equals(mode) || "bot".equals(mode)) {
            Set<OWLAxiom> merged = new HashSet<>(tbox.getAxioms());
            merged.addAll(data.getAxioms());
            Set<OWLEntity> signature = new HashSet<>();
            for (String seed : seeds) {
                IRI seedIri = IRI.create(seed);
                signature.addAll(data.getEntitiesInSignature(seedIri, true));
            }
            ModuleType type = "star".equals(mode) ? ModuleType.STAR : ModuleType.BOT;
            SyntacticLocalityModuleExtractor extractor = new SyntacticLocalityModuleExtractor(manager, data, merged, type);
            Set<OWLAxiom> moduleAxioms = extractor.extract(signature);
            module = manager.createOntology(moduleAxioms, IRI.create(documentIri + "-module"));
            target = module;
        } else if (!Set.of("whole", "khop1", "khop2").contains(mode)) {
            manager.removeOntology(data);
            throw new IllegalArgumentException("unknown mode " + mode);
        }
        ms.put("extract", (System.nanoTime() - extractStarted) / NANOS_PER_MS);
        Map<String, Object> response = new LinkedHashMap<>();
        try {
            long reasonerStarted = System.nanoTime();
            Reasoner reasoner = new Reasoner(new Configuration(), target);
            ms.put("reasoner", (System.nanoTime() - reasonerStarted) / NANOS_PER_MS);
            long consistencyStarted = System.nanoTime();
            boolean consistent = reasoner.isConsistent();
            ms.put("isConsistent", (System.nanoTime() - consistencyStarted) / NANOS_PER_MS);
            long unsatisfiableStarted = System.nanoTime();
            int unsatisfiable = consistent ? reasoner.getUnsatisfiableClasses().getEntitiesMinusBottom().size() : -1;
            ms.put("unsatisfiable", (System.nanoTime() - unsatisfiableStarted) / NANOS_PER_MS);
            reasoner.dispose();
            response.put("op", "check");
            response.put("mode", mode);
            response.put("consistent", consistent);
            response.put("unsatisfiable", (double) unsatisfiable);
            response.put("axioms", (double) axiomCount(target));
            response.put("seeds", (double) seeds.size());
            response.put("ms", ms);
        } finally {
            if (module != null) {
                manager.removeOntology(module);
            }
            manager.removeOntology(data);
        }
        return response;
    }

    private int axiomCount(OWLOntology ontology) {
        int count = 0;
        for (OWLOntology member : ontology.getImportsClosure()) {
            count += member.getAxiomCount();
        }
        return count;
    }

    static final class Json {
        private final String text;
        private int position;

        private Json(String text) {
            this.text = text;
        }

        static Map<String, Object> parseObject(String text) {
            Json parser = new Json(text);
            Object value = parser.value();
            parser.skipWhitespace();
            if (parser.position != text.length() || !(value instanceof Map<?, ?>)) {
                throw new IllegalArgumentException("expected one JSON object per line");
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> object = (Map<String, Object>) value;
            return object;
        }

        private Object value() {
            skipWhitespace();
            char next = text.charAt(position);
            if (next == '{') {
                return object();
            }
            if (next == '[') {
                return array();
            }
            if (next == '"') {
                return string();
            }
            if (text.startsWith("true", position)) {
                position += 4;
                return Boolean.TRUE;
            }
            if (text.startsWith("false", position)) {
                position += 5;
                return Boolean.FALSE;
            }
            if (text.startsWith("null", position)) {
                position += 4;
                return null;
            }
            return number();
        }

        private Map<String, Object> object() {
            Map<String, Object> object = new LinkedHashMap<>();
            position++;
            skipWhitespace();
            if (text.charAt(position) == '}') {
                position++;
                return object;
            }
            while (true) {
                skipWhitespace();
                String key = string();
                skipWhitespace();
                expect(':');
                object.put(key, value());
                skipWhitespace();
                if (text.charAt(position) == ',') {
                    position++;
                    continue;
                }
                expect('}');
                return object;
            }
        }

        private List<Object> array() {
            List<Object> array = new ArrayList<>();
            position++;
            skipWhitespace();
            if (text.charAt(position) == ']') {
                position++;
                return array;
            }
            while (true) {
                array.add(value());
                skipWhitespace();
                if (text.charAt(position) == ',') {
                    position++;
                    continue;
                }
                expect(']');
                return array;
            }
        }

        private String string() {
            expect('"');
            StringBuilder builder = new StringBuilder();
            while (true) {
                char next = text.charAt(position++);
                if (next == '"') {
                    return builder.toString();
                }
                if (next != '\\') {
                    builder.append(next);
                    continue;
                }
                char escaped = text.charAt(position++);
                switch (escaped) {
                    case 'n' -> builder.append('\n');
                    case 't' -> builder.append('\t');
                    case 'r' -> builder.append('\r');
                    case 'b' -> builder.append('\b');
                    case 'f' -> builder.append('\f');
                    case 'u' -> {
                        builder.append((char) Integer.parseInt(text.substring(position, position + 4), 16));
                        position += 4;
                    }
                    default -> builder.append(escaped);
                }
            }
        }

        private Double number() {
            int start = position;
            while (position < text.length() && "+-0123456789.eE".indexOf(text.charAt(position)) >= 0) {
                position++;
            }
            if (start == position) {
                throw new IllegalArgumentException("unexpected character at " + position);
            }
            return Double.parseDouble(text.substring(start, position));
        }

        private void expect(char wanted) {
            if (text.charAt(position) != wanted) {
                throw new IllegalArgumentException("expected '" + wanted + "' at " + position);
            }
            position++;
        }

        private void skipWhitespace() {
            while (position < text.length() && Character.isWhitespace(text.charAt(position))) {
                position++;
            }
        }

        static String write(Object value) {
            if (value == null) {
                return "null";
            }
            if (value instanceof Boolean) {
                return value.toString();
            }
            if (value instanceof Double number) {
                return String.format(Locale.ROOT, "%.4f", number);
            }
            if (value instanceof Map<?, ?> map) {
                StringBuilder builder = new StringBuilder("{");
                boolean first = true;
                for (Map.Entry<?, ?> entry : map.entrySet()) {
                    if (!first) {
                        builder.append(',');
                    }
                    first = false;
                    builder.append(quote(entry.getKey().toString())).append(':').append(write(entry.getValue()));
                }
                return builder.append('}').toString();
            }
            return quote(value.toString());
        }

        private static String quote(String raw) {
            StringBuilder builder = new StringBuilder("\"");
            for (char character : raw.toCharArray()) {
                switch (character) {
                    case '"' -> builder.append("\\\"");
                    case '\\' -> builder.append("\\\\");
                    case '\n' -> builder.append("\\n");
                    case '\r' -> builder.append("\\r");
                    case '\t' -> builder.append("\\t");
                    default -> {
                        if (character < 0x20) {
                            builder.append(String.format(Locale.ROOT, "\\u%04x", (int) character));
                        } else {
                            builder.append(character);
                        }
                    }
                }
            }
            return builder.append('"').toString();
        }
    }
}
