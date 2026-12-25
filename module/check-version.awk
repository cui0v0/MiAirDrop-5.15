$1 == "Packages:" { installed=1; next }
$1 == "Hidden" && $2 == "system" && $3 == "packages:" { exit }
installed {
    for (i = 1; i <= NF; i++) {
        if ($i ~ /^versionCode=[0-9]+$/) {
            sub(/^[^=]+=/, "", $i)
            supported=($i + 0 >= minimum)
            exit
        }
    }
}
END { exit !supported }
