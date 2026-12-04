"""Small curated concept taxonomy for the JEE Main demo: subject → chapter → topic → subtopics.

Every node has a stable ``id`` and a list of ``aliases``. Memory is keyed on ids (see
``app.data.concepts``), never on display names, so:

  * renaming a node: change its name and keep the id; add the old name to ``aliases`` so old
    papers that still use it keep resolving to the same node;
  * an id must never change or be reused once students have memory under it;
  * aliases are matched case- and punctuation-insensitively ("IBP", "integration by parts",
    "Integration-By-Parts" are all the same), within the node's parent.

Subjects are the fixed ``Subject`` enum values and serve as their own ids.

``TAXONOMY`` (plain names, the old shape) is derived from ``CONCEPTS`` for callers that only
need names: the mindmap layout, the paper-import taxonomy endpoint and the sample generator.
"""

from typing import Dict, List, NamedTuple, Tuple


class Node(NamedTuple):
    id: str
    name: str
    aliases: Tuple[str, ...] = ()
    children: Tuple["Node", ...] = ()


def N(id: str, name: str, *aliases: str, children: List[Node] = ()) -> Node:  # noqa: A002
    return Node(id, name, tuple(aliases), tuple(children))


CONCEPTS: Dict[str, List[Node]] = {
    "Mathematics": [
        N("integral-calculus", "Integral Calculus", "Integrals", children=[
            N("integration", "Integration", "Indefinite Integration", "Indefinite Integrals", children=[
                N("integration-by-parts", "Integration by Parts", "IBP", "By Parts"),
                N("substitution", "Substitution", "Integration by Substitution", "u-Substitution"),
                N("standard-integrals", "Standard Integrals", "Basic Integrals", "Integration of Polynomials"),
            ]),
            N("definite-integrals", "Definite Integrals", "Definite Integration", children=[
                N("properties-of-definite-integrals", "Properties of Definite Integrals",
                  "Definite Integral Properties", "King's Property"),
                N("area-under-curves", "Area Under Curves", "Area Under Curve", "Area Between Curves",
                  "Area Under the Curve"),
            ]),
        ]),
        N("differential-calculus", "Differential Calculus", "Differentiation", children=[
            N("limits", "Limits", "Limit", "Limits and Continuity", children=[
                N("lhospitals-rule", "L'Hospital's Rule", "L'Hopital's Rule", "L'Hopital Rule", "L'Hospital Rule",
                  "LHR"),
                N("standard-limits", "Standard Limits", "Standard Limit"),
            ]),
            N("derivatives", "Derivatives", "Differentiation Rules", children=[
                N("basic-derivatives", "Basic Derivatives", "Power Rule", "Derivatives of Standard Functions"),
            ]),
            N("application-of-derivatives", "Application of Derivatives", "Applications of Derivatives", "AOD",
              children=[
                  N("maxima-and-minima", "Maxima and Minima", "Maxima Minima", "Extrema", "Max and Min"),
                  N("monotonicity", "Monotonicity", "Increasing and Decreasing Functions"),
              ]),
        ]),
        N("algebra", "Algebra", children=[
            N("complex-numbers", "Complex Numbers", "Complex Number", children=[
                N("modulus-and-argument", "Modulus and Argument", "Modulus Argument", "Polar Form"),
                N("roots-of-unity", "Roots of Unity", "Cube Roots of Unity", "nth Roots of Unity"),
            ]),
            N("probability", "Probability", children=[
                N("conditional-probability", "Conditional Probability", "Bayes Theorem", "Bayes' Theorem"),
                N("binomial-distribution", "Binomial Distribution", "Binomial Probability"),
            ]),
        ]),
        N("functions-and-equations", "Functions and Equations", children=[
            N("sets-relations-functions", "Sets, Relations and Functions", "Sets and Functions", children=[
                N("sets", "Sets", "Subsets", "Power Set"),
                N("functions", "Functions", "Function Evaluation", "Domain and Range"),
            ]),
            N("quadratic-equations", "Quadratic Equations", "Quadratics", children=[
                N("roots-of-quadratics", "Roots of Quadratic Equations", "Nature of Roots", "Quadratic Roots"),
            ]),
            N("logarithms-and-exponents", "Logarithms and Exponents", "Logarithms", children=[
                N("laws-of-logarithms", "Laws of Logarithms", "Logarithm Rules", "Exponential Equations"),
            ]),
            N("sequences-and-series", "Sequences and Series", "Progressions", children=[
                N("arithmetic-progression", "Arithmetic Progression", "AP", "Sum of n Terms"),
                N("geometric-progression", "Geometric Progression", "GP"),
            ]),
            N("permutations-and-combinations", "Permutations and Combinations", "P&C", children=[
                N("permutations", "Permutations", "Arrangements", "Factorial"),
                N("combinations", "Combinations", "Binomial Coefficient", "nCr"),
            ]),
            N("matrices-and-determinants", "Matrices and Determinants", "Determinants", children=[
                N("determinants", "Determinants", "Determinant of a Matrix", "2x2 Determinant"),
            ]),
        ]),
        N("trigonometry", "Trigonometry", children=[
            N("trigonometric-functions", "Trigonometric Functions", "Trigonometric Ratios", children=[
                N("trigonometric-identities", "Trigonometric Identities", "Trig Identities", "Pythagorean Identity"),
                N("range-of-trigonometric-functions", "Range of Trigonometric Functions", "Maximum Value of sin x"),
            ]),
        ]),
        N("statistics", "Statistics", children=[
            N("measures-of-central-tendency", "Measures of Central Tendency", "Central Tendency", children=[
                N("mean", "Mean", "Arithmetic Mean", "Average"),
            ]),
        ]),
        N("coordinate-geometry", "Coordinate Geometry", "Co-ordinate Geometry", children=[
            N("conic-sections", "Conic Sections", "Conics", children=[
                N("parabola", "Parabola", "Parabolas"),
                N("ellipse", "Ellipse", "Ellipses"),
                N("circles", "Circles", "Circle", "Equation of a Circle"),
            ]),
            N("straight-lines", "Straight Lines", "Straight Line", children=[
                N("distance-and-angles", "Distance and Angles", "Distance and Angle", "Distance Formula"),
                N("slope-of-a-line", "Slope of a Line", "Slope", "Gradient of a Line"),
            ]),
        ]),
        N("vectors-and-3d-geometry", "Vectors and 3D Geometry", "Vectors and Three Dimensional Geometry",
          "Vector and 3D Geometry", children=[
              N("vector-algebra", "Vector Algebra", "Vectors", children=[
                  N("dot-and-cross-product", "Dot and Cross Product", "Dot Product", "Cross Product",
                    "Scalar and Vector Product", "Dot and Cross Products"),
                  N("magnitude-of-a-vector", "Magnitude of a Vector", "Vector Magnitude", "Unit Vectors"),
              ]),
              N("3d-geometry", "3D Geometry", "Three Dimensional Geometry", children=[
                  N("lines-and-planes", "Lines and Planes", "Lines and Planes in 3D"),
              ]),
          ]),
    ],
    "Physics": [
        N("mechanics", "Mechanics", children=[
            N("kinematics", "Kinematics", "Motion", children=[
                N("motion-in-a-straight-line", "Motion in a Straight Line", "Equations of Motion",
                  "Uniformly Accelerated Motion", "1D Motion"),
                N("projectile-motion", "Projectile Motion", "Projectiles", "Motion in a Plane"),
                N("relative-motion", "Relative Motion", "Relative Velocity"),
            ]),
            N("units-and-measurements", "Units and Measurements", "Units and Dimensions", "Physical World", children=[
                N("si-units-and-dimensions", "SI Units and Dimensions", "SI Units", "Dimensional Analysis"),
            ]),
            N("laws-of-motion", "Laws of Motion", "Newton's Laws of Motion", "NLM", children=[
                N("friction", "Friction"),
                N("constraint-motion", "Constraint Motion", "Constraint Relations", "Constrained Motion"),
            ]),
            N("rotational-motion", "Rotational Motion", "Rotation", "Rotational Dynamics", children=[
                N("moment-of-inertia", "Moment of Inertia", "MOI"),
                N("rolling", "Rolling", "Rolling Motion"),
            ]),
        ]),
        N("electromagnetism", "Electromagnetism", "Electricity and Magnetism", children=[
            N("electrostatics", "Electrostatics", children=[
                N("gausss-law", "Gauss's Law", "Gauss Law"),
                N("capacitors", "Capacitors", "Capacitor", "Capacitance"),
            ]),
            N("current-electricity", "Current Electricity", children=[
                N("kirchhoffs-laws", "Kirchhoff's Laws", "Kirchhoff Laws", "Kirchhoff's Law", "KVL and KCL"),
                N("ohms-law", "Ohm's Law", "Ohms Law", "Resistance", "Electric Potential Difference"),
            ]),
            N("magnetism", "Magnetism", "Magnetic Effects of Current", children=[
                N("biot-savart-law", "Biot-Savart Law", "Biot Savart"),
            ]),
        ]),
        N("modern-physics", "Modern Physics", children=[
            N("photoelectric-effect", "Photoelectric Effect", children=[
                N("einsteins-equation", "Einstein's Equation", "Einstein Photoelectric Equation"),
            ]),
            N("nuclei", "Nuclei", "Nuclear Physics", children=[
                N("radioactive-decay", "Radioactive Decay", "Radioactivity", "Half Life"),
            ]),
        ]),
        N("optics", "Optics", children=[
            N("ray-optics", "Ray Optics", "Geometrical Optics", children=[
                N("lenses-and-mirrors", "Lenses and Mirrors", "Mirrors and Lenses", "Lens and Mirror Formula"),
            ]),
            N("wave-optics", "Wave Optics", children=[
                N("youngs-double-slit", "Young's Double Slit", "YDSE", "Young's Double Slit Experiment"),
            ]),
        ]),
        N("oscillations-and-waves", "Oscillations and Waves", "Waves", children=[
            N("wave-motion", "Wave Motion", "Waves on a String", children=[
                N("wave-parameters", "Wave Parameters", "Frequency and Time Period", "Wavelength and Frequency"),
            ]),
            N("simple-harmonic-motion", "Simple Harmonic Motion", "SHM", children=[
                N("shm-equations", "SHM Equations", "Time Period of SHM"),
            ]),
        ]),
        N("thermodynamics", "Thermodynamics", "Heat and Thermodynamics", children=[
            N("laws-of-thermodynamics", "Laws of Thermodynamics", children=[
                N("first-law", "First Law", "First Law of Thermodynamics"),
                N("carnot-engine", "Carnot Engine", "Carnot Cycle"),
            ]),
        ]),
    ],
    "Chemistry": [
        N("physical-chemistry", "Physical Chemistry", children=[
            N("basic-concepts", "Some Basic Concepts of Chemistry", "Mole Concept", children=[
                N("mole-concept", "Mole Concept", "Moles", "Molar Mass", "Stoichiometry"),
            ]),
            N("atomic-structure", "Atomic Structure", "Structure of Atom", children=[
                N("quantum-numbers", "Quantum Numbers", "Orbitals"),
                N("electronic-configuration", "Electronic Configuration", "Shells and Subshells", "Atomic Number"),
            ]),
            N("ionic-equilibrium", "Ionic Equilibrium", "Acids and Bases", children=[
                N("ph-and-acid-strength", "pH and Acid Strength", "pH", "Strong and Weak Acids"),
            ]),
            N("chemical-thermodynamics", "Chemical Thermodynamics", "Thermochemistry", children=[
                N("enthalpy-change", "Enthalpy Change", "Exothermic and Endothermic Reactions", "Enthalpy"),
                N("state-functions", "State Functions", "Intensive and Extensive Properties"),
            ]),
            N("solutions", "Solutions", children=[
                N("colligative-properties", "Colligative Properties", "Elevation in Boiling Point",
                  "Depression in Freezing Point"),
            ]),
            N("redox-reactions", "Redox Reactions", "Redox", children=[
                N("oxidation-number", "Oxidation Number", "Oxidation State"),
            ]),
            N("chemical-kinetics", "Chemical Kinetics", "Kinetics", children=[
                N("rate-laws", "Rate Laws", "Rate Law", "Order of Reaction"),
                N("catalysis", "Catalysis", "Catalyst", "Activation Energy"),
            ]),
            N("electrochemistry", "Electrochemistry", children=[
                N("nernst-equation", "Nernst Equation"),
            ]),
            N("chemical-equilibrium", "Chemical Equilibrium", "Equilibrium", children=[
                N("le-chateliers-principle", "Le Chatelier's Principle", "Le Chatelier Principle"),
            ]),
        ]),
        N("organic-chemistry", "Organic Chemistry", children=[
            N("basic-organic-chemistry", "Basic Organic Chemistry", "General Organic Chemistry", "GOC", children=[
                N("iupac-nomenclature", "IUPAC Nomenclature", "IUPAC Naming", "Nomenclature"),
                N("functional-groups", "Functional Groups", "Functional Group"),
                N("nucleophiles-and-electrophiles", "Nucleophiles and Electrophiles", "Nucleophile", "Electrophile"),
            ]),
            N("hydrocarbons", "Hydrocarbons", children=[
                N("aromatic-substitution", "Aromatic Substitution", "Electrophilic Aromatic Substitution", "Benzene"),
                N("alkenes", "Alkenes", "Alkene Geometry"),
            ]),
            N("polymers", "Polymers", children=[
                N("addition-polymers", "Addition Polymers", "Polymerisation", "Polymerization", "Monomers"),
            ]),
            N("reaction-mechanisms", "Reaction Mechanisms", "Organic Reaction Mechanisms", children=[
                N("sn1-and-sn2", "SN1 and SN2", "SN1/SN2", "Nucleophilic Substitution"),
                N("electrophilic-addition", "Electrophilic Addition", "Electrophilic Addition Reactions"),
            ]),
            N("carbonyl-compounds", "Carbonyl Compounds", "Aldehydes and Ketones", children=[
                N("aldol-and-cannizzaro", "Aldol and Cannizzaro", "Aldol Condensation", "Cannizzaro Reaction"),
                N("tests-for-carbonyls", "Tests for Aldehydes and Ketones", "Tollens' Test", "Fehling's Test"),
            ]),
        ]),
        N("inorganic-chemistry", "Inorganic Chemistry", children=[
            N("chemical-bonding", "Chemical Bonding", "Chemical Bonding and Molecular Structure", children=[
                N("hybridisation", "Hybridisation", "Hybridization"),
                N("molecular-orbital-theory", "Molecular Orbital Theory", "MOT"),
                N("ionic-and-covalent-bonds", "Ionic and Covalent Bonds", "Ionic Bonding", "Covalent Bonding",
                  "Types of Bonds"),
                N("vsepr-theory", "VSEPR Theory", "VSEPR", "Shapes of Molecules", "Molecular Geometry"),
            ]),
            N("coordination-compounds", "Coordination Compounds", "Coordination Chemistry", children=[
                N("isomerism", "Isomerism", "Isomerism in Coordination Compounds"),
                N("crystal-field-theory", "Crystal Field Theory", "CFT"),
                N("coordination-number", "Coordination Number", "Ligands"),
            ]),
            N("periodic-table", "Periodic Table", "Periodicity", "Classification of Elements", children=[
                N("periodic-trends", "Periodic Trends", "Periodic Properties", "Ionization Enthalpy",
                  "Ionisation Energy"),
            ]),
        ]),
    ],
}

TAXONOMY = {
    subject: {ch.name: {tp.name: [st.name for st in tp.children] for tp in ch.children} for ch in chapters}
    for subject, chapters in CONCEPTS.items()
}
