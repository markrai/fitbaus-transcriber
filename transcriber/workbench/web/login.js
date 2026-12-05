const $ = id => document.getElementById(id);

$("login").addEventListener("submit", async event => {
    event.preventDefault();
    $("submit").disabled = true;
    $("error").textContent = "";
    const body = JSON.stringify({
        token: $("token").value,
        username: $("username").value,
        password: $("password").value
    });
    $("token").value = "";
    $("password").value = "";
    try {
        const response = await fetch("login", {
            method: "POST", headers: {"Content-Type": "application/json"}, body
        });
        const value = await response.json();
        if (!response.ok) throw new Error(value.error || "Sign-in failed");
        location.replace("/workbench/");
    } catch (error) {
        $("error").textContent = error.message;
    } finally {
        $("submit").disabled = false;
    }
});
